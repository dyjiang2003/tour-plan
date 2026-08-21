# Tour Plan 旅游攻略程序

输入出发地、多个目的地、返回地、预算、天数、个人偏好,程序自动全网检索(自媒体/票务平台公开内容)并调用大模型综合生成结构化旅行攻略。自带网页前端(HTTP API 同步开放)。

**两种规划模式**:
- **快速规划**:结构化表单(出发地/目的地/预算/天数/偏好/人数/类型),直接出结果
- **对话规划**:自然语言多轮对话,LLM 逐步引导收集需求(每轮一问+快捷回复+主动给方案+推荐地点图片卡),确认后复用同一生成管线——适合对目的地还没概念的用户。回复流式逐字输出;服务端注入当前日期保证时间感知准确;启发式快慢路由(简单对话轮走快速思考档 `LLM_REASONING_EFFORT_FAST`,复杂提问与攻略生成走 `LLM_REASONING_EFFORT`,low/high/max 三档,端点不支持自动降级)

## 快速开始

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/playwright install chromium   # 平台插件需要(小红书/知乎)
cp .env.example .env   # 然后编辑 .env,至少填入 LLM_API_KEY
```

### CLI 调试

```bash
.venv/bin/python main.py                 # 内置示例
.venv/bin/python main.py '{"departure":"上海","destinations":["杭州","苏州"],"return_to":"上海","budget":5000,"days":5,"preferences":"美食、古镇"}'
```

### 启动服务(网页 + API)

```bash
.venv/bin/uvicorn app.api.server:app --host 0.0.0.0 --port 8000 --reload
```

- **网页前端**:http://localhost:8000/(表单 → 实时进度 → 结构化攻略,支持导出与历史记录)
- 接口文档:http://localhost:8000/docs

## API 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/health` | 健康检查 |
| GET | `/api/v1/config/providers` | 查看当前 LLM/搜索/平台配置(不回显 key) |
| GET | `/api/v1/platforms` | 各平台启用状态/登录态/今日请求量 |
| POST | `/api/v1/plan` | 生成旅行攻略(同步,阻塞数分钟) |
| POST | `/api/v1/plan/tasks` | 创建生成任务,立即返回 `task_id`(前端用) |
| GET | `/api/v1/plan/tasks/{id}` | 查询任务状态与结果(running/done/error/cancelled,刷新页面可找回) |
| DELETE | `/api/v1/plan/tasks/{id}` | 取消任务 |
| GET | `/api/v1/plan/tasks/{id}/events` | SSE 进度流:`stage`/`source`/`done`/`error` 事件 |
| POST | `/api/v1/chat/sessions` | 创建对话规划会话,返回 `{session_id, turn}`(turn=开场白+快捷回复) |
| POST | `/api/v1/chat/sessions/{id}/messages` | 发一轮对话,返回 `{turn}`(`reply`/`suggested_replies`/`ready`/`slots`) |
| POST | `/api/v1/chat/sessions/{id}/plan` | 槽位凑齐后创建生成任务,返回 `{task_id}`(复用上述任务/SSE 流程);信息不足 409 |
| GET | `/api/v1/chat/sessions/{id}/stream?message=` | 对话流式版(SSE):`token`(正文片段)/`turn`(含快捷回复/图片卡/槽位)/`error` |
| GET | `/api/v1/img?u=` | 图片代理:抓取外网图片(校验 content-type/大小),供地点卡片使用,失败 404 |
| GET | `/api/v1/amap/staticmap?locs=` | 静态路线图(高德 key 只在服务端,不下发前端),失败 404 |

`POST /api/v1/plan` 请求体:

```json
{
  "departure": "上海",
  "destinations": ["杭州", "苏州"],
  "return_to": "上海",
  "budget": 5000,
  "days": 5,
  "preferences": "美食、古镇",
  "start_date": "2026-08-01",
  "travelers": 3,
  "trip_type": "亲子"
}
```

`start_date` 可选:填了则按该日期查 12306 真实票价;不填则以 7 天后为采样参考并在攻略中注明。
`travelers` 可选(默认 1)、`trip_type` 可选(独自/情侣/亲子/带老人/朋友/团建):预算按全员总预算理解,餐饮门票等按人数考虑。

响应为结构化攻略:每日行程、预算拆分、交通/住宿/门票/美食建议、避坑提示、最佳季节(`best_season`)、必备物品(`packing_list`)、路线交付(`map_image` 城际路线图 + `local_map_image` 目的地内停靠点动线图 + `map_links` 各段导航链接,当地交通方式联动驾车/公交模式)、引用来源。模型输出异常时降级到 `raw` 字段。

```bash
curl -X POST http://localhost:8000/api/v1/plan \
  -H 'Content-Type: application/json' \
  -d '{"departure":"上海","destinations":["杭州"],"return_to":"上海","budget":3000,"days":3,"preferences":"美食"}'
```

## 配置(.env)

### LLM(自由插拔)

任何 OpenAI 兼容接口都能接,改三个值即可:

| 配置项 | 说明 |
|---|---|
| `LLM_PROVIDER` | `openai_compatible`(默认),别名 `openai/deepseek/qwen/moonshot/kimi` |
| `LLM_API_KEY` | 必填,未配置时 `/api/v1/plan` 返回 503 及明确提示 |
| `LLM_BASE_URL` | 如 DeepSeek `https://api.deepseek.com/v1`、Qwen `https://dashscope.aliyuncs.com/compatible-mode/v1`、Moonshot `https://api.moonshot.cn/v1`、Kimi Code `https://api.kimi.com/coding/v1` |
| `LLM_MODEL` | 如 `deepseek-chat`、`qwen-plus`、`kimi-k2.6`、`k3-256k`(Kimi K3 256K,支持思考档) |
| `LLM_REASONING_EFFORT` / `LLM_REASONING_EFFORT_FAST` | 思考档路由:复杂轮/攻略生成(默认 `high`)、简单对话轮(默认 `low`);可选 `low/high/max`,端点不支持自动降级为不传 |

新增非兼容协议的模型:实现 `app/llm/base.py` 的 `LLMProvider.chat()`,在 `app/llm/factory.py` 注册。

### 搜索

| 配置项 | 说明 |
|---|---|
| `SEARCH_PROVIDER` | `duckduckgo`(免费,默认)/ `tavily` |
| `TAVILY_API_KEY` | 选 tavily 时必填;缺 key 自动回退 duckduckgo |
| `SEARCH_RESULTS_PER_QUERY` | 每个查询取结果数,默认 5 |
| `SEARCH_MAX_PAGES` | 最多抓取正文篇数,默认 12 |
| `MAX_CONTENT_CHARS` | 每篇正文截断长度,默认 3000(控制 token) |

全网检索通过搜索引擎实现:对小红书、马蜂窝、知乎(自媒体)和携程、去哪儿(票务)做 `site:` 定向查询。新增数据源:实现 `app/search/base.py` 的 `SearchProvider.search()`。

### 平台插件(app/platforms/)

在搜索引擎之外,直连平台获取更准的数据:

| 平台 | 类型 | 登录 | 说明 |
|---|---|---|---|
| `p12306` | 数据型 | 不需要 | 12306 公开接口,真实车次/票价/余票,作为权威数据注入 LLM prompt;高铁动车优先排序,无直达时自动尝试相邻大站 |
| `zhihu` | 内容型 | **需要** | 知乎搜索接口要求登录(ZERR_NOT_LOGIN),Playwright 加载 cookie 拦截页面自身的 API 响应,全文直接进 prompt |
| `amap` | 数据型 | 需 key | 高德 Web 服务:各交通段驾车距离/时长、目的地天气、酒店 POI 名录、城际+目的地内静态路线图(锚点就近定位,剔除全国同名错位点)、按当地交通方式(驾车/公交/步行/骑行)的导航链接;`AMAP_API_KEY` 未配置时自动跳过 |
| `xhs` | 内容型 | **需要** | ⚠️ 已实测:小红书识别自动化环境本身(与会话无关),无头浏览器强制登录墙,**默认不启用**,启用需自担账号风控风险;内容由 `site:xiaohongshu.com` 兜底 |

**已实测放弃的平台**:小红书(环境指纹拦截,见上);马蜂窝全站腾讯滑块验证码(搜索页/文章页均无法自动通过,也不应绕过),其内容改由 `site:mafengwo.cn` 引擎搜索覆盖;智行火车票与 12306 同源且加价;携程/去哪儿/酒店官网/Airbnb 反爬强且有法律风险,走 `site:` 搜索。

**内容源(`site:` 定向 + 通用正文抓取,无需登录)**:穷游、豆瓣小组(论坛);什么值得买、搜狐、网易(旅游生活);百度经验(攻略指南);8264、磨房、游侠客(户外社区)。分组见 `app/core/queries.py`。已实测不可用:B 站(412 反爬)、背包客栈(连接超时)、途牛(JS 渲染抓不到正文)。

登录(在本机弹出真实浏览器,自己扫码,程序不接触密码/验证码):

```bash
.venv/bin/python -m app.platforms.login xhs           # 小红书扫码登录
.venv/bin/python -m app.platforms.login zhihu         # 知乎扫码登录
.venv/bin/python -m app.platforms.login xhs --check   # 检查 cookie 状态
.venv/bin/python -m app.platforms.login xhs --logout  # 删除本地 cookie
```

未登录的平台自动跳过,不影响其他数据源;`/api/v1/platforms` 可查看各平台状态。

| 配置项 | 说明 |
|---|---|
| `ENABLED_PLATFORMS` | 逗号分隔,默认 `p12306,zhihu`,可裁剪 |
| `SECRETS_DIR` | cookie/限速状态目录,默认 `.secrets/`(0700,已 gitignore) |
| `COOKIE_ENCRYPTION_KEY` | 可选 Fernet 密钥,配置后 cookie 加密落盘。生成:`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` |
| `PLATFORM_MIN/MAX_INTERVAL_SECONDS` | 同平台请求间隔(默认 5-15s 随机抖动,模拟人工) |
| `PLATFORM_MAX_REQUESTS_PER_DAY` | 单平台每日请求上限,默认 200 |

### 账号安全(重要)

- **不碰密码**:登录只在弹出的真实浏览器里由你本人完成,程序不接触密码和验证码;
- **cookie 只存本机**:`.secrets/` 目录 0700、文件 0600,可选 Fernet 加密;绝不上传、不同步、无遥测;日志与异常输出统一脱敏;
- **cookie 不出域**:注入浏览器时按域名过滤,只发给对应平台;
- **只读操作**:平台插件只搜索/浏览,绝不发布、点赞、评论、关注;
- **防封号**:请求间隔随机抖动 + 每日上限 + 单平台并发=1;登录失效只提示不自动重试;
- **强烈建议使用专用小号**登录爬取,与个人主号隔离;`--logout` 可随时删除本地 cookie。

> ⚠️ 合规提示:使用个人账号爬取小红书/知乎违反其用户协议,存在账号被限制的风险,请知情后自行决定;建议专用小号。12306 为免登录公开查询,无此问题。

## 测试

```bash
.venv/bin/python -m pytest tests/ -q
```

83 个单元测试,全部离线可跑(不碰网络、不需要 API key):查询模板、JSON 提取、cookie 加密存储、限速器、数据模型、高德插件(mock httpx)、对话引擎(流式/路由/时间校准/图片卡)、图片搜索(mock ddgs)、规划器组装(含目的地内路线与锚点定位)、API 端点(mock LLM)。

## 架构

```
app/
├── config.py            # pydantic-settings 读 .env
├── models/              # TravelRequest / TravelPlan
├── llm/                 # LLMProvider 抽象 + OpenAI 兼容实现 + 工厂
├── search/              # SearchProvider 抽象 + DuckDuckGo/Tavily + 正文抓取 + 聚合
├── platforms/           # 平台插件:12306(数据型) + 知乎/小红书(内容型,登录态)
│   ├── cookies.py       #   cookie 本地存储(0600/可选加密/脱敏)
│   ├── ratelimit.py     #   限速器(间隔抖动/每日上限/并发=1)
│   ├── login.py         #   扫码登录 CLI
│   └── registry.py      #   按 ENABLED_PLATFORMS 装配
├── core/
│   ├── queries.py       # 目的地×主题查询模板(site: 定向 + 平台短查询)
│   └── planner.py       # 编排:查询→检索→12306 票价→LLM 综合→结构化(含降级)
└── api/                 # FastAPI 路由(预留接口)
```

数据流:`TravelRequest` → 生成多路查询(攻略/门票/住宿/美食/避坑/交通)→ 引擎+平台插件并发搜索、抓正文、去重 → 12306 查各交通段真实票价 → 组装 prompt(票价为权威数据,与检索资料分节)→ LLM 输出 JSON → `TravelPlan`(含来源引用)。单个查询或抓取失败不影响整体;LLM 输出非法 JSON 时自动重试一次,仍失败则降级返回原文。
