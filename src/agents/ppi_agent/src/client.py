"""ppi_agent client — PuppyPi via rosbridge (or mock)."""

from __future__ import annotations

import asyncio
import logging
import math
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

# PuppyPi action-group file basename may differ from logical function name.
ACTION_GROUP_ALIASES: dict[str, str] = {
    "push_up": "push-up01",
}

# Official puppy_demo.py / function_call.py: Stand + Trot before velocity.
# puppy_control boots in LieDown (height=-5); velocity alone walks while prone.
# UI / API use degrees for roll/pitch; ROS Pose expects radians.
_DEFAULT_STANCE_UI: dict[str, float] = {
    "roll_deg": 0.0,
    "pitch_deg": 0.0,
    "yaw": 0.0,
    "height": -10.0,
    "x_shift": -0.6,
    "stance_x": 0.0,
    "stance_y": 0.0,
    "run_time": 500.0,
}
_TROT_GAIT: dict[str, float] = {
    "overlap_time": 0.2,
    "swing_time": 0.3,
    "clearance_time": 0.0,
    "z_clearance": 5.0,
}


def _stance_ui_to_pose(ui: dict[str, float], *, run_time: float | None = None) -> dict[str, float]:
    return {
        "roll": math.radians(float(ui.get("roll_deg", 0.0))),
        "pitch": math.radians(float(ui.get("pitch_deg", 0.0))),
        "yaw": float(ui.get("yaw", 0.0)),
        "height": float(ui.get("height", -10.0)),
        "x_shift": float(ui.get("x_shift", -0.6)),
        "stance_x": float(ui.get("stance_x", 0.0)),
        "stance_y": float(ui.get("stance_y", 0.0)),
        "run_time": float(
            ui.get("run_time", 500.0) if run_time is None else run_time
        ),
    }

MessageCallback = Callable[[str, dict[str, Any]], None]

# Tiny placeholder JPEG for mock image stream (need not decode).
_PLACEHOLDER_JPEG = (
    b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    b"\xff\xd9"
)


class AgentClient(ABC):
    @abstractmethod
    async def connect(self) -> None: ...

    @abstractmethod
    async def close(self) -> None: ...

    @abstractmethod
    async def health(self) -> dict[str, Any]: ...

    @abstractmethod
    async def run_action(
        self, action_def: dict[str, Any], params: dict[str, Any] | None = None
    ) -> dict[str, Any]: ...

    @abstractmethod
    async def subscribe_message(
        self,
        modality: str,
        callback: MessageCallback,
        *,
        poll_hz: float = 2.0,
    ) -> None: ...

    @abstractmethod
    async def unsubscribe_message(self, modality: str) -> None: ...

    def get_stance(self) -> dict[str, Any]:
        return {
            "ok": True,
            "supported": False,
            "stance": dict(_DEFAULT_STANCE_UI),
            "hint": "当前 Agent 不支持站姿标定",
        }

    async def set_stance(self, updates: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.get_stance()

    async def go_home(self) -> dict[str, Any]:
        return {"ok": False, "supported": False, "detail": "unsupported"}

    async def reset_servos(self, *, ids: list[int] | None = None) -> dict[str, Any]:
        return {"ok": False, "supported": False, "detail": "unsupported"}

    async def set_servo_pulse(
        self, servo_id: int, pulse: int, time_ms: int = 500
    ) -> dict[str, Any]:
        return {"ok": False, "supported": False, "detail": "unsupported"}


class _ImagePollMixin:
    """HTTP snapshot polling used by RosbridgeClient (web_video_server)."""

    proxy: dict[str, Any]
    host: str
    _callbacks: dict[str, MessageCallback]
    _tasks: dict[str, asyncio.Task[Any]]

    def _image_snapshot_url(self) -> str:
        topics = self.proxy.get("topics") or {}
        topic = topics.get("image", "/usb_cam/image_raw")
        port = int(self.proxy.get("web_video_port", 8080))
        host = str(self.proxy.get("ip") or self.host)
        return f"http://{host}:{port}/snapshot?topic={topic}"

    async def _poll_image_loop(
        self, callback: MessageCallback, poll_hz: float
    ) -> None:
        import httpx

        period = 1.0 / max(poll_hz, 0.1)
        url = self._image_snapshot_url()
        topics = self.proxy.get("topics") or {}
        topic = topics.get("image", "/usb_cam/image_raw")
        logger.info("ppi image poll start url=%s hz=%.2f", url, poll_hz)
        while True:
            try:
                async with httpx.AsyncClient(timeout=2.0) as http:
                    r = await http.get(url)
                    if r.status_code == 200 and r.content:
                        callback(
                            "image",
                            {
                                "modality": "image",
                                "stamp": time.time(),
                                "encoding": "jpeg",
                                "data": bytes(r.content),
                                "topic": topic,
                            },
                        )
                    else:
                        logger.debug(
                            "ppi snapshot status=%s", r.status_code
                        )
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.debug("ppi snapshot poll error: %s", e)
            await asyncio.sleep(period)

    async def subscribe_message(
        self,
        modality: str,
        callback: MessageCallback,
        *,
        poll_hz: float = 2.0,
    ) -> None:
        modality = modality.strip()
        await self.unsubscribe_message(modality)
        self._callbacks[modality] = callback
        if modality == "image":
            self._tasks[modality] = asyncio.create_task(
                self._poll_image_loop(callback, poll_hz),
                name=f"ppi-sub-{modality}",
            )
        else:
            raise ValueError(f"unsupported modality={modality!r}")

    async def unsubscribe_message(self, modality: str) -> None:
        self._callbacks.pop(modality, None)
        task = self._tasks.pop(modality, None)
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass


class MockClient(AgentClient):
    """Offline UI / queue demo without a real robot."""

    def __init__(self, proxy: dict[str, Any] | None = None) -> None:
        self.proxy = proxy or {}
        self._connected = True
        self._callbacks: dict[str, MessageCallback] = {}
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._cancel = asyncio.Event()
        self.stop_calls = 0
        self._stance_ui = dict(_DEFAULT_STANCE_UI)

    def get_stance(self) -> dict[str, Any]:
        return {
            "ok": True,
            "supported": True,
            "mode": "mock",
            "stance": dict(self._stance_ui),
            "hint": (
                "左前承重过多、右后离地：优先上位机校准左前舵机；"
                "软补偿可试 roll_deg>0（机身右倾卸左前）或略增 x_shift（后移重心）。"
            ),
        }

    async def set_stance(self, updates: dict[str, Any] | None = None) -> dict[str, Any]:
        if updates:
            for key, val in updates.items():
                if key in self._stance_ui:
                    self._stance_ui[key] = float(val)
        out = self.get_stance()
        out["applied"] = True
        return out

    async def go_home(self) -> dict[str, Any]:
        return {"ok": True, "mode": "mock", "supported": True}

    async def reset_servos(self, *, ids: list[int] | None = None) -> dict[str, Any]:
        return {
            "ok": True,
            "mode": "mock",
            "ids": ids or list(range(1, 12)),
            "pulse": 1500,
        }

    async def set_servo_pulse(
        self, servo_id: int, pulse: int, time_ms: int = 500
    ) -> dict[str, Any]:
        return {
            "ok": True,
            "mode": "mock",
            "id": int(servo_id),
            "pulse": int(pulse),
            "time": int(time_ms),
        }

    def request_cancel(self) -> None:
        self._cancel.set()

    def clear_cancel(self) -> None:
        self._cancel.clear()

    async def stop_velocity(self) -> dict[str, Any]:
        self.stop_calls += 1
        self._cancel.set()
        return {"ok": True, "mode": "mock", "stopped": True}

    async def connect(self) -> None:
        self._connected = True
        logger.info("ppi MockClient ready")

    async def close(self) -> None:
        for modality in list(self._tasks):
            await self.unsubscribe_message(modality)
        self._connected = False

    async def health(self) -> dict[str, Any]:
        return {
            "mode": "mock",
            "agent": "ppi_agent",
            "rosbridge": True,
            "ok": True,
        }

    async def run_action(
        self, action_def: dict[str, Any], params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        self.clear_cancel()
        cost = float(action_def.get("cost_time_sec") or 1.0)
        # Interruptible sleep so MotionController cancel is observable in tests.
        remaining = min(cost, 0.35)
        step = 0.05
        while remaining > 0:
            if self._cancel.is_set():
                return {
                    "ok": False,
                    "cancelled": True,
                    "mode": "mock",
                    "agent": "ppi_agent",
                    "function": action_def.get("function"),
                    "params": params or {},
                }
            dt = min(step, remaining)
            await asyncio.sleep(dt)
            remaining -= dt
        return {
            "ok": True,
            "mode": "mock",
            "agent": "ppi_agent",
            "function": action_def.get("function"),
            "params": params or {},
        }

    async def _mock_image_loop(
        self, callback: MessageCallback, poll_hz: float
    ) -> None:
        period = 1.0 / max(poll_hz, 0.1)
        topic = (self.proxy.get("topics") or {}).get("image", "/usb_cam/image_raw")
        while True:
            callback(
                "image",
                {
                    "modality": "image",
                    "stamp": time.time(),
                    "encoding": "jpeg",
                    "data": _PLACEHOLDER_JPEG,
                    "topic": topic,
                },
            )
            await asyncio.sleep(period)

    async def subscribe_message(
        self,
        modality: str,
        callback: MessageCallback,
        *,
        poll_hz: float = 2.0,
    ) -> None:
        modality = modality.strip()
        await self.unsubscribe_message(modality)
        self._callbacks[modality] = callback
        if modality == "image":
            self._tasks[modality] = asyncio.create_task(
                self._mock_image_loop(callback, poll_hz),
                name="ppi-mock-image",
            )
        else:
            raise ValueError(f"unsupported modality={modality!r}")

    async def unsubscribe_message(self, modality: str) -> None:
        self._callbacks.pop(modality, None)
        task = self._tasks.pop(modality, None)
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass


class RosbridgeClient(_ImagePollMixin, AgentClient):
    """Talk to PuppyPi via official rosbridge_websocket (port 9090)."""

    def __init__(self, proxy: dict[str, Any]) -> None:
        self.proxy = proxy
        topics = proxy.get("topics") or {}
        types = proxy.get("message_types") or {}
        self.host = str(proxy.get("ip") or "192.168.1.9")
        self.port = int(proxy.get("rosbridge_port", 9090))
        self.run_action_service = topics.get(
            "run_action_service", "/puppy_control/runActionGroup"
        )
        self.go_home_service = topics.get(
            "go_home_service", "/puppy_control/go_home"
        )
        self.velocity_topic = topics.get("velocity", "/puppy_control/velocity")
        self.pose_topic = topics.get("pose", "/puppy_control/pose")
        self.gait_topic = topics.get("gait", "/puppy_control/gait")
        self.set_servo_topic = topics.get("set_servo", "/puppy_control/setServo")
        self.run_action_type = types.get(
            "run_action", "puppy_control/SetRunActionName"
        )
        self.go_home_type = types.get("go_home", "std_srvs/Empty")
        self.velocity_type = types.get("velocity", "puppy_control/Velocity")
        self.pose_type = types.get("pose", "puppy_control/Pose")
        self.gait_type = types.get("gait", "puppy_control/Gait")
        self.set_servo_type = types.get("set_servo", "puppy_control/SetServo")
        self._ros = None
        self._lock = asyncio.Lock()
        self._callbacks: dict[str, MessageCallback] = {}
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._cancel = asyncio.Event()
        # Stand+Trot applied once until action_group / reconnect (avoid go_home thrash).
        self._walk_stance_ready = False
        self._stance_ui = dict(_DEFAULT_STANCE_UI)

    def get_stance(self) -> dict[str, Any]:
        return {
            "ok": True,
            "supported": True,
            "mode": "ros",
            "stance": dict(self._stance_ui),
            "hint": (
                "左前承重过多、右后离地：先用官方上位机校准左前腿舵机偏差；"
                "软补偿：roll_deg 略正（右倾）、x_shift 略增（后移）、height 略大如 -8～-7（更矮更稳）。"
            ),
        }

    async def set_stance(self, updates: dict[str, Any] | None = None) -> dict[str, Any]:
        if updates:
            for key, val in updates.items():
                if key in self._stance_ui:
                    self._stance_ui[key] = float(val)
        async with self._lock:
            try:
                self._ensure()
            except ConnectionError:
                await self.connect()
            pose = _stance_ui_to_pose(self._stance_ui)
            await asyncio.to_thread(
                self._publish_once, self.pose_topic, self.pose_type, pose
            )
            await asyncio.to_thread(
                self._publish_once, self.gait_topic, self.gait_type, dict(_TROT_GAIT)
            )
            self._walk_stance_ready = True
        out = self.get_stance()
        out["applied"] = True
        out["pose"] = pose
        return out

    def _call_empty_service_sync(self, service_name: str, service_type: str) -> dict[str, Any]:
        import roslibpy  # type: ignore

        ros = self._ensure()
        service = roslibpy.Service(ros, service_name, service_type)
        result = service.call(roslibpy.ServiceRequest({}), timeout=30)
        return dict(result) if result is not None else {"ok": True}

    async def go_home(self) -> dict[str, Any]:
        async with self._lock:
            try:
                self._ensure()
            except ConnectionError:
                await self.connect()
            result = await asyncio.to_thread(
                self._call_empty_service_sync,
                self.go_home_service,
                self.go_home_type,
            )
            # Force re-apply calibrated walk stance on next velocity.
            self._walk_stance_ready = False
        return {"ok": True, "mode": "ros", "service": self.go_home_service, "result": result}

    async def set_servo_pulse(
        self, servo_id: int, pulse: int, time_ms: int = 500
    ) -> dict[str, Any]:
        sid = int(servo_id)
        pul = max(500, min(2500, int(pulse)))
        dur = max(0, min(30000, int(time_ms)))
        async with self._lock:
            try:
                self._ensure()
            except ConnectionError:
                await self.connect()
            await asyncio.to_thread(
                self._publish_once,
                self.set_servo_topic,
                self.set_servo_type,
                {"id": sid, "pulse": pul, "time": dur},
            )
        return {
            "ok": True,
            "mode": "ros",
            "id": sid,
            "pulse": pul,
            "time": dur,
        }

    async def reset_servos(self, *, ids: list[int] | None = None) -> dict[str, Any]:
        """Match PC software「复位舵机」: all listed servos → pulse 1500."""
        target_ids = ids or list(range(1, 12))
        async with self._lock:
            try:
                self._ensure()
            except ConnectionError:
                await self.connect()

            def _reset() -> None:
                for sid in target_ids:
                    self._publish_once(
                        self.set_servo_topic,
                        self.set_servo_type,
                        {"id": int(sid), "pulse": 1500, "time": 1000},
                    )
                    time.sleep(0.05)
                time.sleep(1.0)

            await asyncio.to_thread(_reset)
            self._walk_stance_ready = False
        return {"ok": True, "mode": "ros", "ids": list(target_ids), "pulse": 1500}

    def request_cancel(self) -> None:
        """Signal in-flight velocity sleep to abort and zero velocity."""
        self._cancel.set()

    def clear_cancel(self) -> None:
        self._cancel.clear()

    async def stop_velocity(self) -> dict[str, Any]:
        """Publish zero velocity immediately (best-effort emergency stop).

        Must not await self._lock: run_action holds it during velocity sleep,
        and cancel/emergency_stop must interrupt that path.
        """
        self._cancel.set()
        try:
            if self._ros is None or not self._ros.is_connected:
                return {"ok": False, "mode": "ros", "stopped": False, "error": "not connected"}
            await asyncio.to_thread(
                self._publish_once,
                self.velocity_topic,
                self.velocity_type,
                {"x": 0.0, "y": 0.0, "yaw_rate": 0.0},
            )
            return {"ok": True, "mode": "ros", "stopped": True}
        except Exception as e:
            logger.exception("stop_velocity failed")
            return {"ok": False, "mode": "ros", "stopped": False, "error": str(e)}

    def _ws_url(self) -> str:
        return f"ws://{self.host}:{self.port}"

    def update_host(self, host: str) -> None:
        self.host = host.strip()
        self.proxy["ip"] = self.host

    async def connect(self) -> None:
        try:
            import roslibpy  # type: ignore
        except ImportError as e:
            raise RuntimeError(
                "roslibpy is required for ppi_agent; pip install roslibpy"
            ) from e

        self.host = str(self.proxy.get("ip") or self.host).strip()
        self.port = int(self.proxy.get("rosbridge_port", self.port))

        if self._ros is not None:
            await self.close(shutdown_reactor=False)

        def _connect_sync() -> Any:
            ros = roslibpy.Ros(host=self.host, port=self.port)
            try:
                ros.run(timeout=8)
            except Exception as e:
                try:
                    ros.close()
                except Exception:
                    pass
                raise ConnectionError(
                    f"rosbridge connect failed: {self._ws_url()} ({e})"
                ) from e
            if not ros.is_connected:
                raise ConnectionError(f"rosbridge connect failed: {self._ws_url()}")
            return ros

        self._ros = await asyncio.to_thread(_connect_sync)
        self._walk_stance_ready = False
        logger.info("ppi Rosbridge connected %s", self._ws_url())

    async def close(self, shutdown_reactor: bool = True) -> None:
        for modality in list(self._tasks):
            await self.unsubscribe_message(modality)

        ros = self._ros
        self._ros = None
        self._walk_stance_ready = False
        if ros is None:
            return

        def _close_sync() -> None:
            try:
                if ros.is_connected:
                    ros.close()
            except Exception:
                pass
            if shutdown_reactor:
                try:
                    ros.terminate()
                except Exception:
                    pass

        await asyncio.to_thread(_close_sync)

    def _ensure(self) -> Any:
        if self._ros is None or not self._ros.is_connected:
            raise ConnectionError("rosbridge not connected")
        return self._ros

    async def health(self) -> dict[str, Any]:
        ok = bool(self._ros is not None and self._ros.is_connected)
        return {
            "mode": "ros",
            "agent": "ppi_agent",
            "rosbridge": ok,
            "url": self._ws_url(),
            "ok": ok,
        }

    async def run_action(
        self, action_def: dict[str, Any], params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        params = params or {}
        kind = action_def.get("kind")
        async with self._lock:
            try:
                self._ensure()
            except ConnectionError:
                await self.connect()
            if kind == "action_group":
                # Action groups move servos outside PuppyPose; re-arm walk stance.
                self._walk_stance_ready = False
                return await self._run_action_group(action_def)
            if kind == "velocity":
                return await self._run_velocity(action_def, params)
            raise ValueError(f"unknown action kind: {kind}")

    async def _run_action_group(self, action_def: dict[str, Any]) -> dict[str, Any]:
        import roslibpy  # type: ignore

        ros = self._ensure()
        fn = str(action_def.get("function") or "")
        ros_name = ACTION_GROUP_ALIASES.get(fn, fn)
        name = f"{ros_name}.d6ac"

        def _call() -> dict[str, Any]:
            service = roslibpy.Service(
                ros,
                self.run_action_service,
                self.run_action_type,
            )
            request = roslibpy.ServiceRequest({"name": name, "wait": True})
            result = service.call(request, timeout=60)
            return dict(result) if result is not None else {"success": True}

        result = await asyncio.to_thread(_call)
        return {
            "ok": bool(result.get("success", True)),
            "mode": "ros",
            "agent": "ppi_agent",
            "kind": "action_group",
            "name": name,
            "function": fn,
            "result": result,
        }

    def _publish_once(
        self, topic_name: str, msg_type: str, payload: dict[str, Any]
    ) -> None:
        import roslibpy  # type: ignore

        ros = self._ensure()
        topic = roslibpy.Topic(ros, topic_name, msg_type)
        topic.advertise()
        topic.publish(roslibpy.Message(payload))
        time.sleep(0.05)
        topic.unadvertise()

    def _ensure_walk_stance_sync(self) -> None:
        """Publish Stand+Trot once (official puppy_demo), without go_home thrash.

        puppy_control boots in LieDown; VelocityFun reuses that pose → 趴下迈步.
        Calling go_home/pose every turn causes large gait swings and overshoot.
        Uses the latest calibrated stance from set_stance / console.
        """
        if self._walk_stance_ready:
            return
        # Soft stand: no run_time stop pulse (avoids main-vs-current posture jerk).
        pose = _stance_ui_to_pose(self._stance_ui, run_time=0)
        self._publish_once(self.pose_topic, self.pose_type, pose)
        self._publish_once(self.gait_topic, self.gait_type, dict(_TROT_GAIT))
        time.sleep(0.15)
        self._walk_stance_ready = True

    async def _interruptible_sleep(self, duration: float) -> bool:
        """Sleep in small slices; return True if cancel was requested."""
        remaining = max(0.0, float(duration))
        step = 0.05
        while remaining > 0:
            if self._cancel.is_set():
                return True
            dt = min(step, remaining)
            await asyncio.sleep(dt)
            remaining -= dt
        return self._cancel.is_set()

    async def _run_velocity(
        self, action_def: dict[str, Any], params: dict[str, Any]
    ) -> dict[str, Any]:
        # Align with main tests/console/ros_client.py:
        # velocity from action_def.velocity; angle_deg only from explicit params.
        self.clear_cancel()
        vel = dict(action_def.get("velocity") or {})
        if "x" in params:
            vel["x"] = float(params["x"])
        if "y" in params:
            vel["y"] = float(params["y"])
        if "yaw_rate_deg" in params:
            vel["yaw_rate_deg"] = float(params["yaw_rate_deg"])

        x = float(vel.get("x", 0.0))
        y = float(vel.get("y", 0.0))
        yaw_deg = float(vel.get("yaw_rate_deg", 0.0))
        yaw_rate = math.radians(yaw_deg)
        # Open-loop turn timing: prefer console/params cost_time_sec override.
        # For turns, cost_time_sec is the calibrated duration for 90°, then
        # scale by angle/90 when angle_deg is present.
        if "cost_time_sec" in params:
            cost = float(params["cost_time_sec"])
        else:
            cost = float(action_def.get("cost_time_sec") or 2.0)
        if "angle_deg" in params:
            angle = abs(float(params["angle_deg"]))
            cost = max(0.2, cost * (angle / 90.0))
        else:
            cost = max(0.2, cost)

        await asyncio.to_thread(self._ensure_walk_stance_sync)

        def _publish_vel(vx: float, vy: float, yaw: float) -> None:
            self._publish_once(
                self.velocity_topic,
                self.velocity_type,
                {"x": vx, "y": vy, "yaw_rate": yaw},
            )

        await asyncio.to_thread(_publish_vel, x, y, yaw_rate)
        cancelled = await self._interruptible_sleep(cost)
        await asyncio.to_thread(_publish_vel, 0.0, 0.0, 0.0)
        if cancelled:
            return {
                "ok": False,
                "cancelled": True,
                "mode": "ros",
                "agent": "ppi_agent",
                "kind": "velocity",
                "function": action_def.get("function"),
                "velocity": {"x": x, "y": y, "yaw_rate_deg": yaw_deg},
                "duration_sec": cost,
            }
        return {
            "ok": True,
            "mode": "ros",
            "agent": "ppi_agent",
            "kind": "velocity",
            "function": action_def.get("function"),
            "velocity": {"x": x, "y": y, "yaw_rate_deg": yaw_deg},
            "duration_sec": cost,
        }


def create_client(proxy: dict[str, Any], mode: str = "ros") -> AgentClient:
    mode = (mode or "ros").strip().lower()
    if mode == "mock":
        return MockClient(proxy)
    if mode == "ros":
        return RosbridgeClient(proxy)
    raise ValueError(f"unsupported mode={mode!r}; use ros|mock")
