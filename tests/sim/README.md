# PuppyPi 家庭场景 3D Web 仿真

Python FastAPI 托管页面，Three.js 渲染客厅场景与机器狗。可经 ROS 形 HTTP/WS 接口接收命令，并发布头载前向相机图像。独立于 `src/` 下的 `ppi_agent`。

## 启动

```bash
cd tests/sim
pip install -r requirements.txt
./service.sh          # 后台 :8765
```

浏览器：<http://127.0.0.1:8765/>

**头载相机依赖本页保持打开**：页面内以约 10Hz 从机器狗头部渲染前方 3D 环境，上传到网关。关闭仿真页后图像会过期。

Three.js 已本地化到 `static/vendor/three@0.160.0/`（不依赖外网 CDN）。若仍无画面，打开开发者工具看 hint 条/`three.module.js` 是否 200，并确认 WebGL 未禁用。

## 本地面板

右侧指令列表可手动入队，用于单独调试动画。动作表读 [`configs/actions.json`](configs/actions.json)。

## API

- `GET /api/health` — 健康检查（含 `image_ok` / `image_topic`）
- `POST /api/ros/command` — `{ "topic": "/sim_dog/command", "data": { "function", "params", "cost_time_sec" } }`
- `POST /api/ros/image` — multipart：`topic`、`encoding=jpeg`、`width`、`height`、`frame`（浏览器头载相机上传）
- `GET /stream?topic=/sim_dog/image_raw` — web_video_server 兼容 MJPEG
- `GET /snapshot?topic=/sim_dog/image_raw` — 单帧 JPEG
- `WS /ws/commands` — 向前端推送命令
- `GET /api/scene` / `/api/actions` / `/api/ui`

头载相机参数见 `configs/ui.json` 的 `head_camera`（分辨率、FOV、JPEG 质量、Hz）。
