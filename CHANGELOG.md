# CHANGELOG

## 2026-12-07 — 选项里支持扫码登录（2026.12.7.3）

**时间**：2026-12-07
**原因**：以前扫码登录只能进「媒体 → 云音乐 → 我的音乐 → 扫码登录」，路径深、手机上不好操作；手机号登录在开启二次验证或验证码场景下也用不了。给集成选项补一个扫码入口。
**备份**：改动在 `dev` 分支提交 `dee40e7` 之上，可 `git diff dee40e7` 复核，`git checkout dee40e7 -- custom_components/ha_cloud_music` 回滚。

### 新增

- `config_flow.py`：`async_step_login_qr`。表单内展示二维码（markdown 图片 + 可点开的登录链接），提交即查询扫码结果：
  - `801` 未扫码 → 提示「还没有扫码」，沿用同一张二维码；
  - `802` 已扫码待确认 → 提示「在手机上点确认」；
  - `803` 确认成功 → 写入账号、清空二维码缓存、结束流程；
  - `800` 过期 → 自动换新二维码并提示重新扫。
  二维码 key 复用 `runtime.qr`（300 秒内不重复申请），与媒体库扫码入口共用同一张图。
- 选项菜单「云音乐」新增一级入口「扫码登录」，同时并入「账号登录」子菜单，置顶。
- `const.py`：补二维码状态码 `QR_STATUS_EXPIRED/WAIT_SCAN/WAIT_CONFIRM/OK` 与 `QR_TTL`，避免在流程里写魔法数字。
- `strings.json`、`translations/zh-Hans.json`、`translations/en.json`：新增 `login_qr` 步骤文案与三个二维码相关错误提示。

### 验证

- `python -m compileall`、`pyflakes` 通过；`strings.json` 与两份 translations 均能解析。
- 真实接口（匿名）验证：`weapi/login/qrcode/unikey` 返回 36 位 unikey，`client/login` 未扫码返回 `801 等待扫码`。
- 流程桩测（`probe_qrflow.py`，假 client）：
  - 首次进入渲染 `login_qr` 表单，`description_placeholders` 里二维码图片地址与 `music.163.com/login?codekey=KEY1` 正确；
  - 未扫码提交 → `errors={"base":"qr_wait_scan"}`，且复用同一 key（未重复申请）；
  - 803 提交 → 返回 `create_entry`，账号（含 `vip_type=1`）写入 runtime，二维码缓存清空。
- 未验证：真实 HA 前端页面里的二维码图片渲染效果（不同主题/版本对 description 里 markdown 图片的支持不完全一致，因此同时给了可点开的登录链接兜底）。

## 2026-12-07 — 移除第三方音源，统一网易云 + B 站音轨兜底（2026.12.7.2）

**时间**：2026-12-07
**原因**：喜马拉雅 / 蜻蜓 FM / 乐听头条三个音源维护成本高、可用性差（喜马拉雅还要用户自己贴 Cookie），音源体验不统一；同时网易云账号非会员或曲目无版权时只能报错，用户点歌会被拒。改为只保留网易云一个音源，播放取链按账号身份分流：会员走网易云正常取链，非会员 / 取链失败 / 只给试听片时用哔哩哔哩搜索同名歌曲，取第一条结果的音轨兜底。
**备份**：`extra.py` 删除前的版本仍在 git 历史里；`git checkout fca573c -- custom_components/ha_cloud_music/extra.py` 可单独恢复。改动前工作区状态见上一节（未提交）。

### 新增

- `bilibili.py`：B 站兜底音源。wbi 签名搜索（`x/web-interface/wbi/search/type`，频控时退避重试并回退 `search/all/v2`）→ `x/web-interface/view` 取 `cid` → `x/player/playurl`（移动端 UA + `fnval=4048`）取 DASH 音轨，按 30280/30232/30216 优先挑档，`baseUrl`+`backupUrl` 收集且 `upos` 节点优先，取不到再退 `platform=html5` 的 mp4；标题清洗、时长容差（±max(20s, 1/6)）选片，直链缓存 1500s。
- `runtime.StreamTarget`：一次播放的上游地址 + 请求头 + 是否需要代理 + 来源/标题/时长。
- `runtime.async_play_target()` / `async_stream_target()`：按 `account.vip_type` 与取链结果做分流，网易云失败或 `freeTrialInfo` 试听片时转 B 站。
- 选项里新增开关 `bilibili_fallback`（默认开），关掉后非会员曲目仍按旧行为报错。

### 重写

- `stream.py`：不再固定 302，按 `StreamTarget` 决定直连跳转还是流式代理；B 站音轨强制代理并带 `Referer`；`application/octet-stream` 统一纠正为 `audio/mp4`（否则播放器会当文件下载）；补 `Accept-Ranges`，客户端断开（拖进度条）不再当异常。
- `runtime.stream_url()`：token 除歌曲 id/音质/过期/代理外，新增歌名、歌手、时长，代理视图据此现场重取链接。
- `browse.py`：根节点从 8 个子节点减到 5 个（我的音乐、排行榜、搜索、媒体库、播放队列），删除 `xmly` / `fm/*` / `ting` 路由与相关常量，`_collections_node` / `_collection_node` 去掉 `source` 参数。
- `__init__.py`：配置迁移升到 v5，顺带清掉残留的 `ximalaya_cookie`。
- `config_flow.py`、`const.py`、`strings.json`、`translations/{zh-Hans,en}.json`：设置页去掉喜马拉雅 Cookie 输入，换成 B 站兜底开关。

### 删除

- `extra.py`（喜马拉雅 / 蜻蜓 FM / 乐听头条全部实现）。
- `api/models.py` 的 `SOURCE_XIMALAYA` / `SOURCE_QINGTING` / `SOURCE_LETING`，歌曲来源只剩 `netease`。

### 验证

- `python -m compileall`、`pyflakes` 通过。
- HA 2026.2.3 环境（`smoke_ha.py`）导入与浏览树构造通过：根节点 5 项，我的音乐、曲目节点、空队列节点正常。
- 真实 B 站接口端到端验证（匿名、无 Cookie）：
  - 搜索「稻香 周杰伦」命中，频控触发的空结果在 1.2s 间隔重试后恢复；
  - `resolve()` 走完 view → playurl：`BV1cZ4y1z7Ee` / `cid=560816897`，取到 3 条 30280（192k）音轨，`upos` 排第一；
  - 带 `Referer` + `Range: bytes=0-1023` 拉流返回 `206`、`Content-Range: bytes 0-1023/7686993`；
  - Content-Type 实测仍是 `application/octet-stream`，确认必须由集成代理纠正类型。
- 分流逻辑验证（`probe_flow.py`，stub 网易云一律失败）：非会员 `is_vip=False`，`async_play_target` 返回 `source=bilibili`、`proxy=True`、带 B 站请求头；签名 token → `verify_token` → `async_stream_target` 二次解析命中同一缓存直链；会员标记切换后 `is_vip=True` 生效。
- 未验证：真实 HA 实例 + 实体播放器上的点歌播放（需要用户的网易云登录态与会员状态）。

### 已知限制

- B 站搜索存在短时频控（同 IP 连续请求会返回空结果），已做「1.2s 间隔 + 3 次重试 + all/v2 回退」，极端情况下仍可能取不到。
- B 站兜底音轨听的是视频里的音频（翻奏 / live / 完整版都可能），音质最高 192k，与原曲在长度、版本上可能不一致，歌曲信息仍显示网易云元数据。
- B 站直链约 2 小时过期，缓存 25 分钟；过期后代理视图会自动重取。

## 2026-12-07 — 内置网易云服务，移除外部 NeteaseCloudMusicApi 依赖（2026.12.7.1）

**时间**：2026-12-07
**原因**：原实现把登录、搜索、歌单、直链全部转发给外部 `Binaryify/NeteaseCloudMusicApi` Node 服务，用户必须自行部署接口服务；本次把网易云能力内置到集成内，纯 Python 直连 `music.163.com`。
**备份**：改动前 `dev` 分支工作区干净，基线提交 `fca573c`。需要回滚时执行 `git checkout fca573c -- custom_components/ha_cloud_music README.md`，并恢复被删除的旧文件。

### 新增

- `api/crypto.py`：weapi（AES-CBC 双层 + RSA `encSecKey`）、eapi（AES-ECB）、md5。
- `api/client.py`：`NeteaseClient`，独立 `DummyCookieJar`，手动维护并持久化 Cookie。
- `api/models.py`：`Song` / `Collection` / `Account` / `StreamInfo`，兼容 `ar/al` 与 `artists/album` 两套字段。
- `api/errors.py`：`NeteaseError` / `LoginRequired` / `ApiError` / `LoginFailed`。
- `runtime.py`：登录态与签名密钥持久化（`ha_cloud_music.auth`、`ha_cloud_music.secret`）、启动校验账号、HMAC-SHA256 播放 token、直链解析。
- `browse.py`：`cloudmusic://` 媒体浏览树与 URI 路由（我的音乐、排行榜、搜索、歌单、专辑、歌手、电台、每日推荐、云盘、播放队列、喜马拉雅、蜻蜓 FM、乐听头条）。
- `media_player.py`：每个目标播放器一个代理实体，维护播放队列、随机/单曲循环/列表循环、播完自动切歌、音量/静音/seek 透传。
- `extra.py`：喜马拉雅（榜单/搜索/专辑/直链，需 Cookie）、蜻蜓 FM（分类/频道/直播直链）、乐听头条。
- `stream.py`：`/api/ha_cloud_music/stream`，签名校验后 302 或流式代理（支持 Range）。
- `strings.json`、`translations/zh-Hans.json`。

### 重写

- `__init__.py`：注册 HTTP 视图、创建 runtime、配置迁移到 v4。
- `config_flow.py`：初次添加只选音质和关联播放器；选项菜单支持设置/手机号登录/邮箱登录/Cookie 登录/退出。
- `const.py`、`manifest.json`、`translations/en.json`、`README.md`。

### 删除

- `cloud_music.py`、`browse_media.py`、`http_api.py`、`manifest.py`、`utils.py`、`models/music_info.py`、`models/`。
- 旧的外部 API 地址配置项 `url`（迁移时自动移除）。

### 验证

- `python -m compileall` 通过，`pyflakes` 无告警。
- 真实网易云接口探测通过：
  - 二维码 `unikey` 获取成功；
  - 搜索「晴天」返回曲目；
  - `/api/toplist` 返回飙升榜/新歌榜/原创榜/热歌榜/古典榜；
  - 热歌榜 `3778678` 返回 200 首；
  - 免费曲目获取到 320k 直链（`level=exhigh`，`br=320000`）。
- 在临时 Python 3.13 + Home Assistant 2026.2.3 环境中完成导入级验证：`browse`、`media_player`、`runtime`、`config_flow`、`stream`、`__init__` 全部可导入；浏览树根节点/歌单曲目节点/空队列节点可正常构造。
- 未完成：无真实喜马拉雅 Cookie，喜马拉雅曲目直链解密路径未做端到端播放验证；未在真实 HA 实例中做 UI 点击与投屏播放验收。

### 已知限制

- 音质受账号会员等级与版权限制，拿不到直链时返回明确错误，不静默播放试听片段。
- 喜马拉雅播放需要在集成选项里填 Cookie。
- 旧版登录态不迁移，升级后需重新登录一次。

### 收尾修正

- 播放列表/队列节点改为 `can_expand=True`，避免 HA 媒体库只显示“播放全部”而无法展开曲目。
- 蜻蜓 FM 分类节点使用 `source="fm"`，修复点击分类后错误跳到网易云电台的问题。
- 旧版配置迁移时把 `data` 中残留的播放器/音质字段合并进 `options`，避免升级后代理实体丢失。
- 粘贴 Cookie 解析忽略 `Path` / `Domain` / `Expires` 等属性，避免把它们当 Cookie 发给网易云。
- 封面地址统一补全 `//` / `http://` 协议并转 https，修复部分第三方封面不显示。
- `media_player` 初始化 `media_duration`，避免目标播放器未上报时长时 `_tick` 抛 `AttributeError`。

