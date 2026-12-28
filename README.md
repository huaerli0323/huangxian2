# 云翼 SkyRoute · 自然语言航线规划 Agent（网站版）

把原 `航线规划Agent平台_完整版.py` 的单文件演示，改造成参考 `weather-agent` 的**完整网站式平台**：

-  Landing Page + 交互式工作台 + 航线可视化 + 历史会话 + 模型设置弹窗
-  后端仍是 **FastAPI**，新增 **SQLite 会话与航线持久化**、**SSE 流式输出**
-  大模型走 **OpenAI 兼容协议**（Function Calling），可接 DeepSeek、通义千问、智谱 GLM、Kimi、硅基流动、OpenAI、Ollama 本地模型或任意兼容网关
-  未配置 API Key 时自动进入**演示模式**，用规则解析需求并执行同一套工具，开箱即可体验
-  保留原平台能力：禁飞区 / 气象 / 设备查询、航线规划与安全校验、写入低空平台、本地降级、可选 Whisper 语音

---

## 1. 快速开始

环境要求：Python 3.10+（推荐 3.11 / 3.12）。

```bash
cd route-agent
pip install -r requirements.txt
python app.py
```

浏览器打开：<http://127.0.0.1:8000>

Windows 也可以直接双击 `start.bat`。启动后无需配置即可使用**演示模式**；要接真实大模型，任选下面一种方式：

### 方式 A：网页里配置（推荐）

右上角「⚙ 模型设置」→ 选服务商 → 填 API Key → 「测试连接」→「保存全部设置」，立即生效，无需重启。

### 方式 B：环境变量 / `.env`

复制 `.env.example` 为 `.env` 并填写：

```env
LLM_PROVIDER=deepseek
LLM_API_KEY=sk-你的密钥
LLM_BASE_URL=https://api.deepseek.com/v1
LLM_MODEL=deepseek-chat
```

> `.env` 会在启动时自动加载。也兼容原项目的 `OPENAI_API_KEY` / `OPENAI_BASE_URL` / `OPENAI_MODEL`。
> 环境变量作为初始默认值；网页保存的设置保存在 `data/settings.json`，会覆盖环境变量中的同名字段。

### 内置服务商预设

| 服务商 | provider | 默认 Base URL | 默认模型 |
| --- | --- | --- | --- |
| DeepSeek | `deepseek` | `https://api.deepseek.com/v1` | `deepseek-chat` |
| 通义千问（百炼） | `qwen` | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `qwen-plus` |
| 智谱 GLM | `zhipu` | `https://open.bigmodel.cn/api/paas/v4` | `glm-4-flash` |
| Kimi / Moonshot | `moonshot` | `https://api.moonshot.cn/v1` | `moonshot-v1-8k` |
| 硅基流动 | `siliconflow` | `https://api.siliconflow.cn/v1` | `Qwen/Qwen2.5-7B-Instruct` |
| OpenAI | `openai` | `https://api.openai.com/v1` | `gpt-4o-mini` |
| Ollama 本地 | `ollama` | `http://localhost:11434/v1` | `qwen3:8b` |
| 自定义 | `custom` | 自己填写 | 自己填写 |

Ollama 示例：

```bash
ollama pull qwen3:8b
# 网页里选「Ollama 本地模型」即可，无需 API Key；
# 或设置 LLM_PROVIDER=ollama / LLM_BASE_URL=http://localhost:11434/v1 / LLM_MODEL=qwen3:8b
```

> 模型服务需兼容 OpenAI 的 `/chat/completions` 与 `tools` 字段。若某个接口不支持原生 tools，Agent 会自动降级为 JSON prompt 决策；若模型名或 Key 填错，会在对话中给出可读错误提示。

---

## 2. 它能做什么

### 工作台

- 左侧：历史会话（SQLite 持久化）、新建 / 删除会话
- 中间：自然语言对话、示例需求、SSE 流式回答、可展开的工具调用日志（参数 + 真实返回）
- 右侧「航线工作台」：SVG 俯视航线图、禁飞区、航点编号、安全校验问题、航点表、保存与导出按钮
- 地图完全本地绘制（经纬度 → 米制坐标 → SVG），**不依赖外部地图瓦片或 CDN**，离线可用

### 五个注册工具

| 工具 | 作用 | 说明 |
| --- | --- | --- |
| `check_no_fly_zone` | 查询禁飞 / 限制区 | 配置平台时读 `/api/areas`，否则用示例数据 |
| `get_weather` | 查询实时气象与适航 | 优先 Open-Meteo，失败降级示例数据；给出风速、阵风、温度、湿度、适航判断 |
| `list_devices` | 查询在线设备 | 配置平台时读 `/api/device/online`，否则示例机场 |
| `plan_route` | 生成航点并做安全校验 | 圆形 / 矩形 / 直线；检查高度、半径、航点落入禁飞区、航段穿越禁飞区 |
| `save_route` | 保存最近一次通过校验的航线 | 写低空平台 `POST /api/routes`；失败/未配置时降级保存到 `data/routes/<id>.json` |

### 安全规则与自动避让

- 飞行高度上限：`120 m`
- 圆形航线半径上限：`1000 m`
- 航点与航段（按约 15 m 间隔采样）都会检查是否进入 / 穿越禁飞区
- 模型收到 `safety_passed=false` 时会调整参数重试，最多 3 次；演示模式也会自动做同样的事：
  - 高度超限 → 降到 110 m
  - 半径超限 → 缩小到 900 m 内
  - 禁飞区冲突 → 把中心点（直线的终点一并）向远离禁飞区方向平移，必要时多轮迭代

### 演示模式能理解什么

没有配置模型时，以下类型都能演示：

- `在办公区上空 60 米绕一圈，半径 200 米`
- `在办公区上空 60 米绕一圈，半径 600 米`（航点落入示例禁飞区，自动向外平移避让）
- `规划一个矩形航线，宽 300 米、长 400 米，高度 80 米`
- `从北京飞到上海，高度 100 米，5 个航点`
- `在成都上空 150 米，半径 1500 米，绕 12 个航点`（会展示自动降高、缩半径）
- `查一下禁飞区和天气`
- `查看在线设备`
- `保存刚才的航线`
- 支持 `经度 116.4074 纬度 39.9042`、`坐标 116.4074,39.9042` 形式的坐标

演示模式内置了 40+ 常见城市坐标；真实模型下可用 `city` / `end_city` 参数，默认中心点为北京 `116.4074, 39.9042`。

---

## 3. 低空平台对接

在网页「模型设置」或环境变量中填写：

```env
PLATFORM_BASE_URL=http://192.168.1.100:8080
PLATFORM_USERNAME=admin
PLATFORM_PASSWORD=your-password
# 或直接给 PLATFORM_TOKEN=...
```

适配的接口：

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| `POST` | `/api/auth/login` | 用账号密码换 JWT（兼容 `accessToken` / `access_token` / `token` 等返回字段） |
| `GET` | `/api/device/online` | 在线设备 / 机场。兼容直接数组、`{data: []}`、`{data: {records/list/rows: []}}` |
| `GET` | `/api/areas` | 作业 / 限制区域，取中心点与 `radius` 作为禁飞区参考 |
| `POST` | `/api/routes` | 写入航线，字段与原始版本一致：`routeName`、`routeType`、`waypoints`(JSON 字符串)、`waypointCount`、`globalHeight`、`autoFlightSpeed`、`finishAction` |

- 未填平台地址：设备 / 禁飞区用示例数据，保存写本地 `data/routes/`
- 平台请求失败：自动降级到示例数据 / 本地保存，不会中断对话
- 平台 Token 按 `(地址, 账号, 密码)` 缓存，401 时自动清缓存重登一次
- 原始版本中的 `POST /api/routes` 实体字段假设没有改动；如果你的平台字段不同，改 `tools.save_route_by_id()` 里的 `body` 即可

---

## 4. 项目结构

```text
route-agent/
├── app.py                  # FastAPI 入口：页面、会话、SSE、设置、航线接口
├── agent.py                # Agent 主循环：原生 Function Calling + prompt 降级 + 演示模式
├── tools.py                # 工具注册表、几何计算、安全校验、平台 / 本地保存
├── platform_client.py      # 低空平台会话、自动登录、适配与测试
├── settings.py             # 环境变量 + data/settings.json 配置、服务商预设
├── db.py                   # SQLite：会话、消息、工具日志、航线
├── voice.py                # 可选 Whisper 微调语音转写
├── static/
│   ├── index.html          # 网站首页 + 工作台 + 设置弹窗
│   ├── styles.css          # 明暗主题与响应式样式
│   ├── app.js              # 会话、SSE、地图绘制、设置、语音
│   └── favicon.svg
├── data/                   # 运行时生成：SQLite、settings.json、routes/（已 gitignore）
├── requirements.txt
├── requirements-voice.txt  # 可选语音依赖
├── .env.example
├── start.bat / start.sh
├── Dockerfile / Procfile / render.yaml
├── README.md               # 使用说明
└── DEPLOY.md               # 公网 24 小时在线 + 免费模型部署指南
```

数据默认写入项目目录下的 `data/`：

- `data/route_agent.db`：会话、消息、工具日志、规划过的航线
- `data/settings.json`：网页保存的模型与平台配置（含密钥，明文，勿公开）
- `data/routes/<route_id>.json`：每条通过校验航线的本地备份

---

## 5. 主要 HTTP 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/` | 网站页面 |
| `GET` | `/api/health` | 模式、模型名、工具、平台与语音状态 |
| `GET` | `/api/config` | 兼容旧版的精简状态 |
| `GET` | `/api/settings` | 公开配置（密钥只返回掩码） |
| `POST` | `/api/settings` | 保存模型 / 平台配置；`clear_api_key=true` 可清空 Key |
| `POST` | `/api/settings/test` | 用当前表单或已保存配置测试模型连接 |
| `POST` | `/api/settings/test-platform` | 测试低空平台连接（只读设备接口） |
| `GET` | `/api/tools` | 工具 schema |
| `POST` | `/api/chat` | 兼容旧版：`{question, history}` 或 `{message}` |
| `GET / POST` | `/api/conversations` | 列出 / 新建会话 |
| `GET / DELETE` | `/api/conversations/{id}` | 详情 / 删除 |
| `POST` | `/api/conversations/{id}/chat` | 非流式对话（调试 / 集成用） |
| `POST` | `/api/conversations/{id}/chat/stream` | SSE：`start` → `log`… → `delta`… → `done` |
| `GET` | `/api/routes` | 最近规划过的航线列表 |
| `GET` | `/api/routes/{id}` | 航线详情（含是否已保存） |
| `POST` | `/api/routes/{id}/save?force=1` | 保存指定航线到平台 / 本地 |
| `GET` | `/api/routes/{id}/download` | 下载航线 JSON |
| `GET` | `/api/preview` | 无副作用航线预览（首页用）：`shape`、`radius`、`altitude`、`width`、`height`、`count`、`city` |
| `POST` | `/api/transcribe` | Whisper 语音转写（multipart `file`） |

SSE 事件示例：

```text
event: start
data: {"conv_id":"...","at":1730000000}

event: log
data: {"step":1,"tool":"check_no_fly_zone","ok":true,"arguments":{},"result":{...}}

event: delta
data: "### ✅ 航线已规划完成\n"

event: done
data: {"mode":"llm","engine":"function_calling","error":false,"route":{...}}
```

---

## 6. 可选：Whisper 微调语音

默认不安装重型依赖。需要时：

```bash
pip install -r requirements-voice.txt
# 设置环境变量后重启
WHISPER_MODEL_PATH=C:\models\whisper_finetuned\final
WHISPER_BASE_MODEL=openai/whisper-small
```

- 对话输入框的 🎤 按钮在配置 Whisper 后会录音并上传 `/api/transcribe`
- 未配置 Whisper 时，如果浏览器支持 Web Speech API（Chrome / Edge 等），会自动改用浏览器语音识别
- 两者都不可用时会提示配置方式，不影响文字对话

---

## 7. 部署

> 想做成 **24 小时在线、别人可通过链接访问、模型免费**，请直接看 [`DEPLOY.md`](./DEPLOY.md)。
> 里面给了免费模型（硅基流动 / 智谱）、免费托管（Render + 保活、Oracle Cloud、家里电脑 + Cloudflare Tunnel）的完整步骤，以及公网部署必做的安全设置。

### Docker

```bash
docker build -t skyroute-agent .
docker run -p 8000:8000 \
  -e LLM_PROVIDER=siliconflow -e LLM_API_KEY=sk-xxx \
  -e LLM_BASE_URL=https://api.siliconflow.cn/v1 -e LLM_MODEL=Qwen/Qwen2.5-7B-Instruct \
  -e ADMIN_PASSWORD=你的管理员密码 -e RATE_LIMIT_PER_MINUTE=10 \
  skyroute-agent
```

### Render / Railway

仓库已包含 `render.yaml` 和 `Procfile`。推送到 GitHub 后在 Render 选 Blueprint，按提示填写 `LLM_API_KEY` 等环境变量即可。

> 免费实例文件系统是临时的，重新部署后 SQLite / `data/` 会重置；生产环境建议挂载持久磁盘或换 PostgreSQL，并给站点加访问控制。

### 公网部署的安全设置（已内置）

本服务已内置两项公网安全能力，通过环境变量开启：

- `ADMIN_PASSWORD`：设置后，「模型/平台设置」的保存与测试接口需要请求头 `X-Admin-Password`，防止他人篡改你的模型配置、消耗你的免费额度。网页「模型设置」顶部会多出一个管理员密码输入框。
- `RATE_LIMIT_PER_MINUTE`：每个 IP 每分钟允许的对话请求数，默认 15，`0` 表示不限制。公网部署建议设为 `10` 左右，防止免费模型额度被刷爆。

### Nginx 反向代理

SSE 需要关闭代理缓冲：

```nginx
location / {
    proxy_pass http://127.0.0.1:8000;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_buffering off;
    proxy_cache off;
    proxy_read_timeout 180s;
}
```

---

## 8. 从原始单文件版本迁移

| 原始版本 | 网站版 |
| --- | --- |
| 运行后访问内嵌 HTML | 访问独立 `static/` 网站，首页 + 工作台 |
| 全局 `LAST_ROUTE` | 每次运行独立的 `RunContext`，支持并发请求 |
| 只支持 Ollama 原生 `/api/chat` | OpenAI 兼容协议；Ollama 也可用 `/v1` 接口 |
| 固定 `OLLAMA_BASE` / `MODEL` | 环境变量 + 网页设置 + 服务商预设 |
| 前端聊天 + 简单 SVG | 历史会话、SSE、航线工作台、航点表、保存/导出、模型设置 |
| 无持久化 | SQLite 会话 + 工具日志 + 航线记录 + 本地 JSON 备份 |
| `GET /api/config`、`POST /api/chat`、`POST /api/transcribe` | 均保留兼容 |
| 原始 `NO_FLY_ZONES`（默认中心点位于禁飞区内，首次规划必失败） | 示例禁飞区移到 `(116.4000, 39.9042)` 半径 120m，默认 200m 圆可一次通过；更大半径仍可演示自动避让 |

---

## 9. 常见问题

**Q：页面显示「演示模式 · 未配置模型」，但我已经填了 Key？**
A：检查是否点了「保存全部设置」；或环境变量是否拼写正确。也可以点「测试当前连接」看具体错误。

**Q：测试连接报 404 / 模型不存在？**
A：多数兼容服务的 Base URL 需要带 `/v1`（智谱是 `/api/paas/v4`）。检查模型名大小写；部分模型（如推理模型）可能不支持 tools，可换普通对话模型。

**Q：为什么规划结果里航点数和矩形边长不一致？**
A：矩形航线会额外返回一个与起点重合的闭合航点，所以「宽 300 × 长 400」显示 5 个航点（4 个角点 + 闭合点），这是有意保留的。

**Q：保存按钮和 Agent 自动保存有什么区别？**
A：Agent 在安全校验通过后会自动调用 `save_route`；右侧按钮可以手动再次保存当前工作台航线（支持 `force=1` 强制重写）。未配置平台时两者都保存到 `data/routes/`。

**Q：地图为什么没有底图？**
A：为了离线可用和不依赖第三方地图 Key，使用本地绘制的 SVG 俯视图；有底图需求时可把 `drawMap()` 替换为 Leaflet / 高德 / Cesium。

**Q：安全提示**
A：`data/settings.json` 会以明文保存 API Key 与平台密码。不要把 `data/` 或 `.env` 提交到公开仓库；公网部署请加登录鉴权，并优先用环境变量或密钥管理服务。
