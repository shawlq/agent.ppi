"""PuppyPi Web Console — load agents from src/agents/*_agent, camera + action queue."""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import shutil
import subprocess
import sys
import textwrap
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent
REPO_ROOT = ROOT.parents[1]
AGENTS_ROOT = REPO_ROOT / "src" / "agents"
STATIC = ROOT / "static"
CONFIGS = ROOT / "configs"

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("console")


def _load_json(path: Path) -> Any:
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def _mode() -> str:
    return os.environ.get("CONSOLE_MODE", "ros").strip().lower()


def _list_agents() -> list[dict[str, str]]:
    if not AGENTS_ROOT.is_dir():
        return []
    items: list[dict[str, str]] = []
    for path in sorted(AGENTS_ROOT.iterdir()):
        if not path.is_dir():
            continue
        if not path.name.endswith("_agent"):
            continue
        proxy_path = path / "proxy" / "proxy.json"
        if not proxy_path.is_file():
            continue
        items.append({"name": path.name, "path": str(path)})
    return items


def _load_agent_module(agent_name: str):
    client_path = AGENTS_ROOT / agent_name / "src" / "client.py"
    if not client_path.is_file():
        raise FileNotFoundError(f"missing client: {client_path}")
    mod_name = f"agent_client_{agent_name}"
    spec = importlib.util.spec_from_file_location(mod_name, client_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {client_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)
    return module


def _proxy_to_robot_view(proxy: dict[str, Any], agent_name: str, mode: str) -> dict[str, Any]:
    topics = proxy.get("topics") or {}
    return {
        "agent": agent_name,
        "ip": proxy.get("ip"),
        "robot_host": proxy.get("ip"),
        "rosbridge_port": proxy.get("rosbridge_port"),
        "web_video_port": proxy.get("web_video_port"),
        "sim_http_port": proxy.get("sim_http_port"),
        "image_topic": topics.get("image"),
        "topics": topics,
        "message_types": proxy.get("message_types") or {},
        "mode": mode,
    }


def _param_def(
    name: str,
    label: str,
    default: Any,
    *,
    step: float | None = None,
    min_v: float | None = None,
    max_v: float | None = None,
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "name": name,
        "label": label,
        "type": "number",
        "default": default,
    }
    if step is not None:
        item["step"] = step
    if min_v is not None:
        item["min"] = min_v
    if max_v is not None:
        item["max"] = max_v
    return item


def _enrich_action_params(action: dict[str, Any]) -> dict[str, Any]:
    """Expose every calibratable field in action.params for the console UI."""
    out = dict(action)
    existing = list(out.get("params") or [])
    by_name = {
        str(p.get("name")): dict(p)
        for p in existing
        if isinstance(p, dict) and p.get("name")
    }
    kind = str(out.get("kind") or "")
    fn = str(out.get("function") or "")
    cost_default = float(out.get("cost_time_sec") or 1.0)
    is_turn = fn in ("turn_left", "turn_right") or "angle_deg" in by_name

    def upsert(spec: dict[str, Any]) -> None:
        name = str(spec["name"])
        if name in by_name:
            cur = by_name[name]
            for key, val in spec.items():
                cur.setdefault(key, val)
            by_name[name] = cur
        else:
            by_name[name] = spec

    if kind == "velocity":
        vel = out.get("velocity") or {}
        upsert(_param_def("x", "x cm/s", float(vel.get("x", 0.0)), step=0.5, min_v=-20, max_v=20))
        upsert(_param_def("y", "y cm/s", float(vel.get("y", 0.0)), step=0.5, min_v=-20, max_v=20))
        upsert(
            _param_def(
                "yaw_rate_deg",
                "角速度 °/s",
                float(vel.get("yaw_rate_deg", 0.0)),
                step=1.0,
                min_v=-51,
                max_v=51,
            )
        )
        upsert(
            _param_def(
                "cost_time_sec",
                "90°时长 s" if is_turn else "时长 s",
                cost_default,
                step=0.1,
                min_v=0.2,
            )
        )
        if is_turn:
            upsert(_param_def("angle_deg", "角度 °", 90, step=1, min_v=1, max_v=360))
    else:
        # action_group / sim_command: always allow duration override for online tuning
        upsert(
            _param_def(
                "cost_time_sec",
                "90°时长 s" if is_turn else "时长 s",
                cost_default,
                step=0.1,
                min_v=0.2,
            )
        )
        if is_turn:
            upsert(_param_def("angle_deg", "角度 °", 90, step=1, min_v=1, max_v=360))

    preferred = (
        ["x", "y", "yaw_rate_deg", "angle_deg", "cost_time_sec"]
        if kind == "velocity"
        else ["angle_deg", "cost_time_sec"]
    )
    ordered: list[dict[str, Any]] = []
    seen: set[str] = set()
    for name in preferred:
        if name in by_name:
            ordered.append(by_name[name])
            seen.add(name)
    # Keep any extra declared params after the preferred calibration fields.
    for p in existing:
        name = str(p.get("name") or "")
        if name and name in by_name and name not in seen:
            ordered.append(by_name[name])
            seen.add(name)
    for name, spec in by_name.items():
        if name not in seen:
            ordered.append(spec)
            seen.add(name)

    out["params"] = ordered
    return out


def _enrich_actions(actions: list[Any]) -> list[dict[str, Any]]:
    return [
        _enrich_action_params(a) if isinstance(a, dict) else a for a in actions
    ]


async def _close_client(client: Any) -> None:
    if client is None:
        return
    try:
        await client.close()
    except Exception:
        pass


class AgentLoadError(Exception):
    """Typed load failure for API → toast."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message


async def load_agent(app: FastAPI, agent_name: str) -> dict[str, Any]:
    agent_dir = AGENTS_ROOT / agent_name
    proxy_path = agent_dir / "proxy" / "proxy.json"
    if not proxy_path.is_file():
        raise AgentLoadError(
            "proxy 缺失",
            f"未找到 proxy 文件:\n{proxy_path}",
        )

    try:
        proxy = _load_json(proxy_path)
    except json.JSONDecodeError as e:
        raise AgentLoadError(
            "proxy JSON 异常",
            f"解析失败: {proxy_path}\n"
            f"行 {e.lineno} 列 {e.colno}: {e.msg}\n"
            f"{e}",
        ) from e
    except OSError as e:
        raise AgentLoadError(
            "proxy 读取失败",
            f"无法读取 {proxy_path}\n{e}",
        ) from e

    try:
        module = _load_agent_module(agent_name)
    except Exception as e:
        raise AgentLoadError(
            "client 脚本异常",
            f"加载 {agent_name}/src/client.py 失败\n"
            f"{type(e).__name__}: {e}",
        ) from e

    mode = _mode()
    # sim_agent ignores CONSOLE_MODE; ppi uses ros|mock.
    if agent_name == "sim_agent":
        client_mode = "sim"
    else:
        client_mode = mode

    try:
        create_client = getattr(module, "create_client")
        new_client = create_client(proxy, client_mode)
    except Exception as e:
        raise AgentLoadError(
            "client 初始化异常",
            f"create_client() 失败\n{type(e).__name__}: {e}",
        ) from e

    old = getattr(app.state, "client", None)
    await _close_client(old)

    app.state.agent_name = agent_name
    app.state.proxy = proxy
    app.state.actions = {
        "actions": _enrich_actions(list(proxy.get("actions") or []))
    }
    app.state.mode = client_mode if agent_name == "sim_agent" else mode
    app.state.robot = _proxy_to_robot_view(proxy, agent_name, app.state.mode)
    app.state.client = new_client

    connect_error: str | None = None
    ip = proxy.get("ip") or ""
    try:
        await new_client.connect()
    except Exception as e:
        connect_error = (
            f"按 proxy.ip 连接失败\n"
            f"ip={ip!r}\n"
            f"{type(e).__name__}: {e}"
        )
        logger.warning("agent %s connect failed: %s", agent_name, e)

    return {
        "ok": connect_error is None,
        "agent": agent_name,
        "mode": app.state.mode,
        "actions": len(app.state.actions["actions"]),
        "robot": app.state.robot,
        "connect_error": connect_error,
        "error_kind": "连接失败" if connect_error else None,
    }


class RunBody(BaseModel):
    function: str
    params: dict[str, Any] = Field(default_factory=dict)


class ConnectBody(BaseModel):
    host: str


class LoadAgentBody(BaseModel):
    name: str


class StanceBody(BaseModel):
    roll_deg: float | None = None
    pitch_deg: float | None = None
    yaw: float | None = None
    height: float | None = None
    x_shift: float | None = None
    stance_x: float | None = None
    stance_y: float | None = None
    run_time: float | None = None


class ServoDeviationBody(BaseModel):
    deviations: dict[str, int] = Field(default_factory=dict)
    save: bool = False


class ServoPulseBody(BaseModel):
    id: int
    pulse: int = 1500
    time_ms: int = 500


class ServoResetBody(BaseModel):
    ids: list[int] | None = None


SERVO_LEGEND: list[dict[str, Any]] = [
    {"id": 1, "label": "右前上 FR1", "leg": "FR"},
    {"id": 2, "label": "右前下 FR2", "leg": "FR"},
    {"id": 3, "label": "左前上 FL1", "leg": "FL"},
    {"id": 4, "label": "左前下 FL2", "leg": "FL"},
    {"id": 5, "label": "右后上 BR1", "leg": "BR"},
    {"id": 6, "label": "右后下 BR2", "leg": "BR"},
    {"id": 7, "label": "左后上 BL1", "leg": "BL"},
    {"id": 8, "label": "左后下 BL2", "leg": "BL"},
    {"id": 9, "label": "臂/爪 9", "leg": "ARM"},
    {"id": 10, "label": "臂 10", "leg": "ARM"},
    {"id": 11, "label": "臂 11", "leg": "ARM"},
]


def _ssh_cfg(proxy: dict[str, Any], robot: dict[str, Any]) -> dict[str, str]:
    ssh = proxy.get("ssh") if isinstance(proxy.get("ssh"), dict) else {}
    host = str(robot.get("robot_host") or robot.get("ip") or proxy.get("ip") or "")
    pw_env = str(ssh.get("password_env") or "PPI_SSH_PASSWORD")
    return {
        "host": host,
        "user": str(ssh.get("user") or os.environ.get("PPI_SSH_USER") or "pi"),
        "docker": str(ssh.get("docker") or os.environ.get("PPI_DOCKER_NAME") or "puppypi"),
        # Official PuppyPi default; override with PPI_SSH_PASSWORD when needed.
        "password": os.environ.get(pw_env)
        or os.environ.get("PPI_SSH_PASSWORD")
        or "raspberrypi",
    }


def _ssh_docker_python(proxy: dict[str, Any], robot: dict[str, Any], py_code: str) -> dict[str, Any]:
    """Run a short Python snippet inside the robot's puppypi container via SSH."""
    cfg = _ssh_cfg(proxy, robot)
    if not cfg["host"]:
        raise RuntimeError("robot host empty; load ppi_agent first")
    remote_py = textwrap.dedent(py_code).strip() + "\n"
    docker_cmd = (
        f"docker exec -i -u ubuntu -w /home/ubuntu {cfg['docker']} "
        f"/bin/bash -lc {json.dumps('python3 -')}"
    )
    ssh_cmd = [
        "ssh",
        "-o",
        "StrictHostKeyChecking=no",
        "-o",
        "ConnectTimeout=8",
        f"{cfg['user']}@{cfg['host']}",
        docker_cmd,
    ]
    env = os.environ.copy()
    if cfg["password"]:
        if not shutil.which("sshpass"):
            raise RuntimeError(
                "需要 sshpass，或配置免密 SSH；也可 export PPI_SSH_PASSWORD=..."
            )
        ssh_cmd = ["sshpass", "-p", cfg["password"], *ssh_cmd]
    proc = subprocess.run(
        ssh_cmd,
        input=remote_py,
        capture_output=True,
        text=True,
        timeout=40,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(err or f"ssh/docker exit {proc.returncode}")
    out = (proc.stdout or "").strip()
    # Last JSON line is the payload.
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            return json.loads(line)
    raise RuntimeError(f"no JSON in remote output:\n{out}")


def _read_servo_deviations(proxy: dict[str, Any], robot: dict[str, Any]) -> dict[str, Any]:
    return _ssh_docker_python(
        proxy,
        robot,
        """
        import json, sys
        sys.path.insert(0, "/home/ubuntu/software/puppypi_control")
        from servo_controller import getServoDeviation
        path = "/home/ubuntu/software/puppypi_control/servo_deviation.json"
        file_vals = {}
        try:
            with open(path, encoding="utf-8") as f:
                file_vals = {str(k): int(v) for k, v in json.load(f).items()}
        except Exception as e:
            file_vals = {"_error": str(e)}
        live = {}
        for i in range(1, 12):
            try:
                live[str(i)] = int(getServoDeviation(i))
            except Exception as e:
                live[str(i)] = None
        print(json.dumps({"ok": True, "file": file_vals, "live": live, "path": path}))
        """,
    )


def _apply_servo_deviations(
    proxy: dict[str, Any],
    robot: dict[str, Any],
    deviations: dict[str, int],
    *,
    save: bool,
) -> dict[str, Any]:
    payload = json.dumps({str(k): int(v) for k, v in deviations.items()})
    save_flag = "True" if save else "False"
    return _ssh_docker_python(
        proxy,
        robot,
        f"""
        import json, sys
        sys.path.insert(0, "/home/ubuntu/software/puppypi_control")
        from servo_controller import setServoDeviation, saveServoDeviation, getServoDeviation, updatePulse
        vals = json.loads({payload!r})
        applied = {{}}
        for k, v in vals.items():
            sid = int(k)
            dev = max(-100, min(100, int(v)))
            setServoDeviation(sid, dev)
            try:
                updatePulse(sid)
            except Exception:
                pass
            applied[str(sid)] = int(getServoDeviation(sid))
        saved = False
        if {save_flag}:
            saveServoDeviation()
            saved = True
            path = "/home/ubuntu/software/puppypi_control/servo_deviation.json"
            with open(path, "w", encoding="utf-8") as f:
                json.dump({{str(i): int(getServoDeviation(i)) for i in range(1, 12)}}, f)
        print(json.dumps({{"ok": True, "applied": applied, "saved": saved}}))
        """,
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.agent_name = None
    app.state.proxy = {}
    app.state.actions = {"actions": []}
    app.state.client = None
    app.state.mode = _mode()
    app.state.robot = {
        "agent": None,
        "robot_host": "",
        "mode": app.state.mode,
        "image_topic": None,
        "topics": {},
    }

    default_agent = os.environ.get("CONSOLE_AGENT", "").strip()
    if default_agent:
        try:
            await load_agent(app, default_agent)
        except Exception as e:
            logger.warning("default agent load failed (%s): %s", default_agent, e)

    yield

    await _close_client(getattr(app.state, "client", None))


app = FastAPI(title="PuppyPi Console", version="0.2.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/api/agents")
def api_agents() -> JSONResponse:
    return JSONResponse({"agents": _list_agents()})


@app.post("/api/agents/load")
async def api_agents_load(body: LoadAgentBody, request: Request) -> JSONResponse:
    name = (body.name or "").strip()
    if not name.endswith("_agent"):
        raise HTTPException(status_code=400, detail="name must end with _agent")
    if any(ch in name for ch in ("/", "\\", "..", " ")):
        raise HTTPException(status_code=400, detail="invalid agent name")
    try:
        result = await load_agent(request.app, name)
        health = {"ok": False}
        client = request.app.state.client
        if client is not None:
            try:
                health = await client.health()
            except Exception as e:
                health = {"ok": False, "error": str(e)}
        result["health"] = health
        # Connect failures still return 200 so UI can show toast + keep actions.
        return JSONResponse(result)
    except AgentLoadError as e:
        logger.exception("load agent failed (%s)", e.kind)
        return JSONResponse(
            {
                "ok": False,
                "error_kind": e.kind,
                "detail": e.message,
            },
            status_code=400,
        )
    except FileNotFoundError as e:
        return JSONResponse(
            {"ok": False, "error_kind": "文件缺失", "detail": str(e)},
            status_code=404,
        )
    except Exception as e:
        logger.exception("load agent failed")
        return JSONResponse(
            {
                "ok": False,
                "error_kind": "未知异常",
                "detail": f"{type(e).__name__}: {e}",
            },
            status_code=502,
        )


@app.get("/api/actions")
def api_actions(request: Request) -> JSONResponse:
    return JSONResponse(request.app.state.actions)


@app.get("/api/stance")
def api_stance_get(request: Request) -> JSONResponse:
    if request.app.state.client is None or not request.app.state.agent_name:
        raise HTTPException(status_code=400, detail="load an agent first")
    client = request.app.state.client
    if hasattr(client, "get_stance"):
        return JSONResponse(client.get_stance())
    return JSONResponse(
        {
            "ok": False,
            "supported": False,
            "detail": "agent has no get_stance",
        }
    )


@app.post("/api/stance")
async def api_stance_set(body: StanceBody, request: Request) -> JSONResponse:
    if request.app.state.client is None or not request.app.state.agent_name:
        raise HTTPException(status_code=400, detail="load an agent first")
    client = request.app.state.client
    if not hasattr(client, "set_stance"):
        raise HTTPException(status_code=400, detail="agent has no set_stance")
    updates = {k: v for k, v in body.model_dump().items() if v is not None}
    try:
        result = await client.set_stance(updates)
        return JSONResponse(result)
    except Exception as e:
        logger.exception("set stance failed")
        raise HTTPException(status_code=502, detail=str(e)) from e


@app.get("/api/servos")
def api_servos_get(request: Request) -> JSONResponse:
    if request.app.state.client is None or request.app.state.agent_name != "ppi_agent":
        raise HTTPException(status_code=400, detail="load ppi_agent first")
    try:
        data = _read_servo_deviations(request.app.state.proxy, request.app.state.robot)
        return JSONResponse(
            {
                "ok": True,
                "supported": True,
                "legend": SERVO_LEGEND,
                "deviations": data.get("live") or data.get("file") or {},
                "file": data.get("file") or {},
                "live": data.get("live") or {},
                "hint": (
                    "狗第一人称：FR右前 FL左前 BR右后 BL左后。"
                    "偏差范围 -100~100；已顶格需拆舵盘重装。"
                    "向左倾：可试减小右侧(ID1/2)偏差或增大左侧(ID3/4)。"
                ),
            }
        )
    except Exception as e:
        logger.exception("read servo deviation failed")
        raise HTTPException(status_code=502, detail=str(e)) from e


@app.post("/api/servos/deviation")
def api_servos_deviation(body: ServoDeviationBody, request: Request) -> JSONResponse:
    if request.app.state.client is None or request.app.state.agent_name != "ppi_agent":
        raise HTTPException(status_code=400, detail="load ppi_agent first")
    if not body.deviations:
        raise HTTPException(status_code=400, detail="deviations required")
    try:
        clipped = {
            str(int(k)): max(-100, min(100, int(v)))
            for k, v in body.deviations.items()
        }
        result = _apply_servo_deviations(
            request.app.state.proxy,
            request.app.state.robot,
            clipped,
            save=bool(body.save),
        )
        return JSONResponse(result)
    except Exception as e:
        logger.exception("set servo deviation failed")
        raise HTTPException(status_code=502, detail=str(e)) from e


@app.post("/api/servos/pulse")
async def api_servos_pulse(body: ServoPulseBody, request: Request) -> JSONResponse:
    if request.app.state.client is None or request.app.state.agent_name != "ppi_agent":
        raise HTTPException(status_code=400, detail="load ppi_agent first")
    client = request.app.state.client
    try:
        result = await client.set_servo_pulse(body.id, body.pulse, body.time_ms)
        return JSONResponse(result)
    except Exception as e:
        logger.exception("set servo pulse failed")
        raise HTTPException(status_code=502, detail=str(e)) from e


@app.post("/api/servos/reset")
async def api_servos_reset(body: ServoResetBody, request: Request) -> JSONResponse:
    if request.app.state.client is None or request.app.state.agent_name != "ppi_agent":
        raise HTTPException(status_code=400, detail="load an agent first")
    client = request.app.state.client
    try:
        result = await client.reset_servos(ids=body.ids)
        return JSONResponse(result)
    except Exception as e:
        logger.exception("reset servos failed")
        raise HTTPException(status_code=502, detail=str(e)) from e


@app.post("/api/servos/go_home")
async def api_servos_go_home(request: Request) -> JSONResponse:
    if request.app.state.client is None or request.app.state.agent_name != "ppi_agent":
        raise HTTPException(status_code=400, detail="load ppi_agent first")
    client = request.app.state.client
    try:
        result = await client.go_home()
        return JSONResponse(result)
    except Exception as e:
        logger.exception("go_home failed")
        raise HTTPException(status_code=502, detail=str(e)) from e


@app.get("/api/robot")
def api_robot(request: Request) -> JSONResponse:
    robot = dict(request.app.state.robot)
    robot["mode"] = request.app.state.mode
    robot["agent"] = request.app.state.agent_name
    return JSONResponse(robot)


@app.post("/api/connect")
async def api_connect(body: ConnectBody, request: Request) -> JSONResponse:
    host = (body.host or "").strip()
    if not host:
        raise HTTPException(status_code=400, detail="host is required")
    if any(ch in host for ch in ("/", " ", "\t", "\n")) or "://" in host:
        raise HTTPException(status_code=400, detail="invalid host")

    if request.app.state.client is None or not request.app.state.agent_name:
        raise HTTPException(status_code=400, detail="load an agent first")

    proxy = request.app.state.proxy
    proxy["ip"] = host
    request.app.state.robot["ip"] = host
    request.app.state.robot["robot_host"] = host

    client = request.app.state.client
    if hasattr(client, "update_host"):
        client.update_host(host)
    try:
        await client.connect()
        health = await client.health()
        return JSONResponse(
            {
                "ok": bool(health.get("ok")),
                "robot_host": host,
                "agent": request.app.state.agent_name,
                "mode": request.app.state.mode,
                "ros": health,
            }
        )
    except Exception as e:
        logger.exception("connect failed")
        raise HTTPException(status_code=502, detail=str(e)) from e


@app.get("/api/health")
async def api_health(request: Request) -> JSONResponse:
    agent_name = request.app.state.agent_name
    robot = request.app.state.robot
    client = request.app.state.client
    if client is None or not agent_name:
        return JSONResponse(
            {
                "ok": False,
                "mode": request.app.state.mode,
                "agent": None,
                "ros": {"ok": False},
                "video": {"ok": False, "url": None},
                "robot_host": robot.get("robot_host") or robot.get("ip"),
                "detail": "no agent loaded",
            }
        )

    ros_info = await client.health()
    topics = robot.get("topics") or {}
    image_topic = topics.get("image") or robot.get("image_topic")
    host = robot.get("robot_host") or robot.get("ip")
    video_ok = False
    video_url = None

    if request.app.state.mode == "mock" and agent_name != "sim_agent":
        video_ok = True
        video_url = "/static/img/placeholder.svg"
    elif agent_name in ("ppi_agent", "sim_agent"):
        web_video_port = (
            robot.get("web_video_port")
            or robot.get("sim_http_port")
            or (8765 if agent_name == "sim_agent" else 8080)
        )
        video_url = f"http://{host}:{web_video_port}/stream?topic={image_topic}"
        if agent_name == "sim_agent":
            # Prefer sim health.image_ok (fresh head-camera frame).
            video_ok = bool(ros_info.get("image_ok"))
            if not video_ok and ros_info.get("ok"):
                try:
                    async with httpx.AsyncClient(timeout=1.0) as http:
                        r = await http.get(
                            f"http://{host}:{web_video_port}/api/health"
                        )
                        if r.status_code == 200:
                            video_ok = bool(r.json().get("image_ok"))
                except Exception:
                    video_ok = False
        else:
            try:
                async with httpx.AsyncClient(timeout=2.0) as http:
                    r = await http.get(f"http://{host}:{web_video_port}/")
                    video_ok = r.status_code < 500
            except Exception:
                video_ok = False
    else:
        video_ok = False
        video_url = None

    ok = bool(ros_info.get("ok"))
    if agent_name == "ppi_agent" and request.app.state.mode != "mock":
        ok = ok and video_ok

    return JSONResponse(
        {
            "ok": ok,
            "mode": request.app.state.mode,
            "agent": agent_name,
            "ros": ros_info,
            "video": {"ok": video_ok, "url": video_url},
            "robot_host": host,
        }
    )


@app.get("/api/camera/stream")
async def camera_stream(request: Request):
    """Proxy web_video_server / sim MJPEG for same-origin <img>."""
    agent_name = request.app.state.agent_name
    mode = request.app.state.mode

    if agent_name is None or (mode == "mock" and agent_name != "sim_agent"):
        return FileResponse(
            STATIC / "img" / "placeholder.svg",
            media_type="image/svg+xml",
            headers={"Cache-Control": "no-cache"},
        )

    if agent_name not in ("ppi_agent", "sim_agent"):
        return FileResponse(
            STATIC / "img" / "placeholder.svg",
            media_type="image/svg+xml",
            headers={"Cache-Control": "no-cache"},
        )

    robot = request.app.state.robot
    topics = robot.get("topics") or {}
    default_topic = (
        "/sim_dog/image_raw" if agent_name == "sim_agent" else "/usb_cam/image_raw"
    )
    image_topic = topics.get("image") or robot.get("image_topic") or default_topic
    host = robot.get("robot_host") or robot.get("ip")
    port = robot.get("web_video_port") or robot.get("sim_http_port") or (
        8765 if agent_name == "sim_agent" else 8080
    )
    url = f"http://{host}:{port}/stream?topic={image_topic}"

    client = httpx.AsyncClient(timeout=None)
    try:
        req = client.build_request("GET", url)
        resp = await client.send(req, stream=True)
    except Exception as e:
        await client.aclose()
        raise HTTPException(status_code=502, detail=f"camera unreachable: {e}") from e

    if resp.status_code != 200:
        await resp.aclose()
        await client.aclose()
        raise HTTPException(status_code=502, detail=f"camera HTTP {resp.status_code}")

    media = resp.headers.get("content-type", "multipart/x-mixed-replace;boundary=frame")

    async def gen():
        try:
            async for chunk in resp.aiter_bytes():
                if await request.is_disconnected():
                    break
                yield chunk
        except Exception as e:
            logger.warning("camera proxy error: %s", e)
        finally:
            await resp.aclose()
            await client.aclose()

    return StreamingResponse(
        gen(),
        media_type=media,
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.post("/api/action/run")
async def action_run(body: RunBody, request: Request) -> JSONResponse:
    if request.app.state.client is None or not request.app.state.agent_name:
        raise HTTPException(status_code=400, detail="load an agent first")

    actions = request.app.state.actions.get("actions") or []
    action_def = next((a for a in actions if a.get("function") == body.function), None)
    if action_def is None:
        raise HTTPException(status_code=400, detail=f"unknown action: {body.function}")

    client = request.app.state.client
    try:
        health = await client.health()
        if not health.get("ok"):
            await client.connect()
        result = await client.run_action(action_def, body.params)
        return JSONResponse(result)
    except Exception as e:
        logger.exception("action run failed")
        raise HTTPException(status_code=502, detail=str(e)) from e
