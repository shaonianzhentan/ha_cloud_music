# 云音乐

在 Home Assistant 里使用的网易云音乐集成。

从 `2026.12.7.1` 起，**网易云服务直接内置在集成里**：不需要再部署
`NeteaseCloudMusicApi`，也不需要购买第三方接口。登录、搜索、歌单、榜单、
每日推荐、云盘、歌曲直链都在 HA 进程内完成。

从 `2026.12.7.2` 起，**只保留网易云一个音源**（原来的喜马拉雅 / 蜻蜓 FM /
乐听头条已移除）；非会员或曲目拿不到完整音轨时，自动去哔哩哔哩搜索同名歌曲，
取第一条结果的音频兜底，保证点歌都能出声。

[![hacs_badge](https://img.shields.io/badge/Home-Assistant-%23049cdb)](https://www.home-assistant.io/)
[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://github.com/hacs/integration)

---

## 安装

1. HACS → 集成 → 右上角菜单 → 自定义存储库，添加本仓库地址，类型选「集成」。
2. 安装后重启 Home Assistant，刷新页面。
3. 设置 → 设备与服务 → 添加集成 → 搜索「云音乐」。

首次添加只需要选两件事：

- **默认音质**：标准 / 较高 / 极高 / 无损 / Hi-Res（受账号会员等级限制）
- **关联播放器**：真正出声的 `media_player` 实体，可多选

集成会为每个关联播放器生成一个代理实体 `media_player.yun_yin_le_xxx`，
在媒体浏览器里选它即可。

> 代理实体本身不发声，它把队列和播放地址转交给选中的播放器。
> 支持投屏、DLNA、Cast、MPD、Windows 播放器等能播放 http 音频的设备。

## 登录

三种方式，任选其一：

1. **集成选项扫码**（推荐）：云音乐 → 配置 → 扫码登录，表单里直接出二维码，
   用网易云 APP 扫完在手机上确认，再点「提交」检查登录状态。
2. **账号密码**：云音乐 → 配置 → 账号登录 → 手机号 / 邮箱 / 粘贴 Cookie。
3. **媒体库扫码**：媒体 → 云音乐 → 我的音乐 → 扫码登录，扫完点「检查登录」。

扫码用同一套 `unikey` 票据，选项和媒体库共用同一张二维码，5 分钟内有效；
过期会提示并自动换新图。登录态保存在 HA 的 `.storage/ha_cloud_music.auth`，
重启不会丢。不登录也能用：搜索、榜单、歌单、歌手、电台、免费曲目。

## 能播什么

- 排行榜、歌单、专辑、歌手热门、电台节目
- 每日推荐歌曲、每日推荐歌单
- 我喜欢的音乐、我的歌单、我的云盘、收藏的电台 / 歌手
- 搜索（媒体库里是「热门搜索」，也可以直接用 URI 传关键词）

播放队列支持上一首 / 下一首 / 随机 / 单曲循环 / 列表循环，播放结束自动切歌。

## URI 播放

在自动化、脚本或 `media_player.play_media` 里可以直接用：

| 内容 | 地址 |
|---|---|
| 歌单 | `cloudmusic://163/playlist?id=25724904` |
| 专辑 | `cloudmusic://163/album?id=34720827` |
| 电台 | `cloudmusic://163/radio/playlist?id=1008` |
| 歌手 | `cloudmusic://163/artist/playlist?id=2116` |
| 每日推荐 | `cloudmusic://163/my/daily` |
| 我喜欢的音乐 | `cloudmusic://163/my/ilike` |
| 我的云盘 | `cloudmusic://163/my/cloud` |
| 搜索歌曲并播放第一首 | `cloudmusic://play/song?kv=关键词` |
| 搜索歌手并播放 | `cloudmusic://play/singer?kv=关键词` |
| 搜索歌单并播放 | `cloudmusic://play/list?kv=关键词` |
| 搜索电台并播放 | `cloudmusic://play/radio?kv=关键词` |

示例：

```yaml
service: media_player.play_media
target:
  entity_id: media_player.yun_yin_le_mpd
data:
  media_content_id: "cloudmusic://163/playlist?id=25724904"
  media_content_type: music
```

## 音质与 VIP

播放取链按账号身份分流：

1. **会员账号**：按音质设置正常取网易云直链（320k / 无损 / Hi-Res）。
2. **非会员账号**：免费曲目照常播；会员曲目只会给 30 秒试听片，这时改用 B 站音频。
3. **会员也取不到**（版权下架、地区限制）：同样改用 B 站音频。

B 站兜底的做法：用「歌名 歌手」搜索视频 → 取第一条结果 → 解析 DASH 音轨
（30280/30232/30216，最高 192k）→ 由 HA 代理转发（B 站直链必须带 `Referer`，
且会把 Content-Type 报成 `application/octet-stream`，所以不能直接把地址给播放器）。
不想用兜底可以在选项里关掉「非会员 / 无版权曲目用哔哩哔哩音轨兜底」。

- 未登录：一般只能拿到 128k / 免费曲目。
- 如果播放器不跟随 302 跳转（少数老设备），在选项里打开「代理播放」，
  音频会经 HA 转发，代价是占用一点带宽。

## 目录结构

```
custom_components/ha_cloud_music/
├── __init__.py          # 入口、配置迁移、视图注册
├── api/                 # 内置网易云服务
│   ├── crypto.py        # weapi / eapi 加密
│   ├── client.py        # 登录、搜索、歌单、直链
│   ├── models.py        # Song / Collection / Account
│   └── errors.py
├── bilibili.py          # B 站兜底音源（wbi 搜索 + 音轨解析）
├── runtime.py           # 登录态持久化、取链分流、播放地址签名
├── browse.py            # 媒体浏览树、URI 路由
├── media_player.py      # 代理播放器与播放队列
├── stream.py            # /api/ha_cloud_music/stream
└── config_flow.py
```

## 从旧版升级

旧版配置里保存的是外部接口地址（`url`）和第三方音源 Cookie（`ximalaya_cookie`），
升级后首次启动会自动迁移：

- 删除 `url` / `ximalaya_cookie` 字段，配置版本升到 5；
- 不再请求外部 `NeteaseCloudMusicApi`，也不再出现喜马拉雅 / 蜻蜓 FM / 乐听头条入口；
- 之前的关联播放器会保留，登录态需要重新登录一次。

## 常见问题

**Q：为什么实体是 `media_player.yun_yin_le_xxx`，不是播放器本身？**

A：集成不接管声卡，只负责「找歌 + 出地址」。代理实体把地址交给目标播放器，
因此可以同时挂多个播放器（客厅、卧室、Windows）。

**Q：搜不到某首歌 / 播放报错？**

A：网易云对版权和会员限制很严。非会员点会员曲目时会自动去 B 站找音频兜底；
如果 B 站也搜不到（或已关掉兜底开关），才会报「需要会员或没有版权」。

**Q：二维码图片是哪来的？**

A：只有二维码图片走公共渲染服务 `api.qrserver.com`，登录票据和音乐数据都在
本地生成和请求，不经过第三方。

## 关联项目

- https://github.com/shaonianzhentan/cloud_music_mpd
- https://github.com/shaonianzhentan/ha_windows

## License

MIT
