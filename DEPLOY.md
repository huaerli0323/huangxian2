# 公网部署指南：24 小时在线 + 免费模型

目标：让这个航线规划网站可以被其他人通过链接访问、长期在线，并且**不花钱 / 尽量不花钱**。

先说结论（务必先看）：

> **“完全免费 + 真正 7×24 稳定在线”在公网托管领域基本不存在免费的银弹。**
> 免费方案要么会“休眠”（首次访问要等几十秒）、要么要求你有一台能一直开机的电脑 / 服务器。
> 本项目能保证的是：**模型可以免费**（硅基流动 / 智谱免费模型），**网站可以免费托管并做到基本 24 小时可访问**（配合保活），代价是首次访问可能稍慢、数据在免费平台上会不定期重置。

---

## 一、免费模型怎么选（先解决模型）

本网站走 OpenAI 兼容协议，已经内置了免费模型服务商预设，无需改代码。

### 推荐方案 A：硅基流动 SiliconFlow（国内直连、注册即用、有免费模型）

1. 打开 <https://siliconflow.cn/> 注册账号（手机号即可，**不需要绑定信用卡**）。
2. 在控制台「API 密钥」里新建一个密钥，复制 `sk-...`。
3. 在网站「模型设置」里选择「硅基流动 SiliconFlow」，模型名填免费模型，例如：
   - `Qwen/Qwen2.5-7B-Instruct`
   - 或控制台里标注「免费」的其他模型（以官网当日标注为准）
4. 填入 API Key → 「测试连接」→ 通过后「保存全部设置」。

对应的环境变量写法：

```env
LLM_PROVIDER=siliconflow
LLM_BASE_URL=https://api.siliconflow.cn/v1
LLM_MODEL=Qwen/Qwen2.5-7B-Instruct
LLM_API_KEY=sk-你的密钥
```

### 推荐方案 B：智谱 GLM-4-Flash（免费额度、国内直连）

1. 打开 <https://open.bigmodel.cn/> 注册。
2. 创建 API Key。
3. 选择「智谱 GLM」，模型填 `glm-4-flash`。

```env
LLM_PROVIDER=zhipu
LLM_BASE_URL=https://open.bigmodel.cn/api/paas/v4
LLM_MODEL=glm-4-flash
LLM_API_KEY=你的密钥
```

> 注意：免费模型的并发、每分钟请求数和每日额度都有限制。别人高频访问可能触发限流。所以公网部署时**一定要设置限流和管理员密码**（见第四节，我已经加好了）。

---

## 二、24 小时在线托管方案对比

| 方案 | 费用 | 是否真正 24h | 首次访问速度 | 难度 | 数据持久化 |
| --- | --- | --- | --- | --- | --- |
| A. Render 免费 + 保活 | 免费 | 基本是（会休眠，保活后约 1~2 分钟冷启动偶尔出现） | 偶有几十秒冷启动 | 低 | 否（重启会清空 SQLite） |
| B. Oracle Cloud 永久免费 VPS | 免费（需信用卡验证，不扣费） | 是 | 快 | 高（SSH/防火墙/服务配置） | 是（可挂盘或本机磁盘） |
| C. 家里电脑 + Cloudflare Tunnel | 免费（电费除外） | 是（电脑必须一直开机） | 取决于网络 | 中 | 是 |
| D. 便宜 VPS（如 ¥20~30/月） | 少量 | 是 | 快 | 中 | 是 |

**给你的建议：**

- 想最省事、能接受偶尔冷启动和数据重置 → 选 **A（Render + UptimeRobot 保活）**。
- 想要真正稳定、免费、可长期挂 SQLite → 选 **B（Oracle Cloud）**，但需要你愿意折腾服务器。
- 家里有一台可以一直开机的电脑 → 选 **C（Cloudflare Tunnel）**，免费且稳定，前提是电脑不关机。

下面重点写 A 和 C，因为这是“最接近免费且可操作”的两条路。

---

## 三、方案 A：Render 免费 + 保活（推荐先试这个）

### 第 1 步：把代码推到 GitHub

1. 注册 <https://github.com/>。
2. 新建一个**私有仓库**（Private，避免把密钥传上去）。
3. 把 `route-agent` 整个文件夹推上去：

```bash
cd route-agent
git init
git add .
git commit -m "skyroute agent"
git branch -M main
git remote add origin https://github.com/你的用户名/skyroute-agent.git
git push -u origin main
```

> 项目里的 `.gitignore` 已经忽略了 `data/` 和 `.env`，所以密钥、数据库不会进仓库。

### 第 2 步：在 Render 部署

1. 打开 <https://render.com/>，用 GitHub 账号登录（免费）。
2. 点「New +」→「Blueprint」，选择你刚推的仓库。仓库里已经带 `render.yaml`，会自动识别。
3. 在 Environment 里填环境变量（**不要填进仓库**）：

```env
LLM_PROVIDER=siliconflow
LLM_BASE_URL=https://api.siliconflow.cn/v1
LLM_MODEL=Qwen/Qwen2.5-7B-Instruct
LLM_API_KEY=sk-你的密钥
ADMIN_PASSWORD=你自己设一个管理员密码
RATE_LIMIT_PER_MINUTE=10
```

4. 部署完成后，Render 会给你一个 `https://你的服务名.onrender.com` 链接，其他人打开这个链接就能用。

> 也可以不 Blueprint，直接「New +」→「Web Service」→ 选仓库 → 运行时 Python，Start Command 填：
> `uvicorn app:app --host 0.0.0.0 --port $PORT`

### 第 3 步：用 UptimeRobot 保活（避免休眠）

Render 免费服务 **15 分钟没人访问就会休眠**，下次访问要等几十秒。用免费监控把它“叫醒”：

1. 打开 <https://uptimerobot.com/> 注册（免费）。
2. 新建一个 HTTP(s) Monitor，URL 填你的 `https://xxx.onrender.com/api/health`，间隔选 5 分钟。
3. 保存后它每 5 分钟访问一次，服务就不会休眠。

> 即便如此，Render 免费偶尔仍会重启，重启后 `data/` 里的会话和已保存航线会清空（因为免费磁盘是临时的）。**模型 Key 用环境变量配置，不受影响**。对演示网站来说够用；如果在意历史记录，换方案 B/C。

---

## 四、方案 C：家里电脑 + Cloudflare Tunnel（免费且稳定，电脑要开机）

适合你有一台能长期开机的 Windows 电脑。

1. 注册 <https://dash.cloudflare.com/>（免费）。
2. 按 Cloudflare Zero Trust → Networks → Tunnels 的指引，下载 `cloudflared`，创建一条 Tunnel，把你本地 `http://localhost:8000` 暴露成一个公网域名（Cloudflare 会给一个 `xxx.trycloudflare.com`，也可以绑自己的域名）。
3. 在本机用环境变量启动服务：

```bat
set LLM_PROVIDER=siliconflow
set LLM_BASE_URL=https://api.siliconflow.cn/v1
set LLM_MODEL=Qwen/Qwen2.5-7B-Instruct
set LLM_API_KEY=sk-你的密钥
set ADMIN_PASSWORD=你的管理员密码
set RATE_LIMIT_PER_MINUTE=10
python app.py
```

4. 把 Cloudflare 给的公网链接发给别人即可。

> 优点：免费、真正的 7×24（电脑不关就行）、SQLite 数据保存在你电脑上不会丢。
> 缺点：电脑休眠/关机/断网就不可用；需要保持 Cloudflare Tunnel 进程常驻（可设成开机自启）。

---

## 五、我已经替你加好的安全加固（公网必须）

原始版本里，「模型设置」接口任何人都能改。公网一开放，别人能改掉你的 Key、或疯狂调用消耗免费额度。所以我加了：

1. **管理员密码**：设置环境变量 `ADMIN_PASSWORD=你的密码` 后，`POST /api/settings`、`/api/settings/test`、`/api/settings/test-platform` 都必须带请求头 `X-Admin-Password` 才能操作。网页「模型设置」里多了一个「管理员密码」输入框，填对了才能保存/测试。
2. **限流**：设置 `RATE_LIMIT_PER_MINUTE=10`，每个 IP 每分钟最多发 10 次对话请求，防止被刷爆免费额度。
3. 密钥只在服务端，页面只显示掩码，不返回明文。

如果你走 Render 部署，记得把 `ADMIN_PASSWORD` 和 `RATE_LIMIT_PER_MINUTE` 一起填到 Render 的 Environment 里。

---

## 六、你需要人工完成的操作清单

| 步骤 | 谁来 | 说明 |
| --- | --- | --- |
| 注册硅基流动 / 智谱，拿到免费 API Key | 你 | 手机号注册即可，不用信用卡 |
| 注册 GitHub 并推代码（方案 A） | 你 | 建议用 Private 仓库 |
| 注册 Render 并部署 | 你 | 按第三节操作 |
| 注册 UptimeRobot 保活 | 你 | 免费，5 分钟一次 |
| 设置 `ADMIN_PASSWORD`、`RATE_LIMIT_PER_MINUTE` | 你 | 在 Render Environment 里填 |
| 用手机/别的电脑打开链接测试 | 你 | 验证别人能访问 |

代码层面我已经全部改好并测过，你不需要再改代码，只需要按上面几处“点一点、填一填”。

---

## 七、常见坑

1. **访问 401 “需要管理员密码”**：说明服务端设置了 `ADMIN_PASSWORD`，在「模型设置」顶部填管理员密码即可。
2. **对话报“模型调用失败 / API Key 无效”**：检查 Environment 里 `LLM_API_KEY` 是否正确、模型名是否填了免费模型（免费模型名要一字不差，含大小写）。
3. **别人的会话保存后，刷新不见了**：Render 免费磁盘是临时的，重启会清空 SQLite；换 Oracle/家里电脑可持久保存。
4. **限流 429**：`RATE_LIMIT_PER_MINUTE` 设太低了，调大一点，但别太高以免免费额度被刷爆。
5. **模型返回 429 / 额度不足**：免费模型并发和日额度有限，多人同时用会限流；升级付费模型或降低限流阈值。

---

## 八、一句话总结

- **模型免费**：用硅基流动或智谱免费模型，网页里选对应预设填 Key 即可。
- **网站免费上线**：最省事是 Render + UptimeRobot；想真正稳定免费是 Oracle Cloud 或家里电脑 + Cloudflare Tunnel。
- **安全**：我已加好管理员密码 + 限流，你部署时记得设置 `ADMIN_PASSWORD` 和 `RATE_LIMIT_PER_MINUTE`。
- **你需要做的**：注册几个免费账号、填几个环境变量、点几次部署。
