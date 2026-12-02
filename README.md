# 视频下载器

`yt-dlp` 直接贴推文链接时，敏感帖会拿到 `TweetTombstone`。这个工具走 FxTwitter / VxTwitter 解析媒体直链再下载。

也支持黑料网、海角网的 `/archives/` 详情页：页面里的 DPlayer HLS（AES-128）会自动解析、解密、转成 MP4。海角永久站 `hjw01.com` 直连会被 Cloudflare 重置，界面里填本机代理（例如 `http://127.0.0.1:7890`）即可，网页本身免登录。

黄果短剧 `huangguoai.com/archives/<id>/` 页面里没有播放地址。工具会 POST `/api/posts/<id>/playback` 换 AES-128 m3u8，签名过期时重新换链并断点续传。`huangguoai.com/video/<id>` 和 `/video/<id>/ep-N/` 是分集短剧，会按选集把全集展开成多条任务，存到以剧名命名的子目录。界面里直接贴关键词（例如「女友」）或搜索链接 `huangguoai.com/search/video/女友/`，会列出封面和剧名，勾选后再下所选剧的全集，不会整页全下。这个站直连会超时，需要本机代理。

eve568 播放页（`/v/adult-long-video/play/<id>`）和搜索页（`/v/adult-long-video/search?keyword=...` 或全局 `/v/search?keyword=...`）都会先登录拿 JWT。搜索页按每页 30 条把结果全部展开成播放任务再下载。全局 `/v/search` 会存到以关键词命名的子目录，例如 `downloads/清原みゆう/`。入口 `u`/`n`/`s` 失效时会调用旁边的 `xh/get_video_url.py`（默认账号 `a10006`）换最新入口。CDN 直链大约 15 分钟过期，下载过程中会刷新签名并断点续传。

## 可视化界面（推荐）

```bash
python3 xdl.py --serve
```

浏览器会打开 `http://127.0.0.1:8787`：

- 左侧粘贴一条或多条推文 / 黑料网 / 海角网 archives / 黄果短剧 / eve568 链接。直接贴名字时，用「关键词渠道」选黄果或 eve568，先出封面再勾选下载
- 右侧是已下载列表，点封面即可播放
- 可取消任务、换保存目录、在访达中显示、删除文件

默认保存到项目下的 `downloads/`。

界面左侧可配置下载代理，支持：

- `system`：跟终端环境变量走（`https_proxy` / `http_proxy`）
- `direct`：强制直连
- `http://127.0.0.1:7890` 或 `socks5://127.0.0.1:1080`

点「测试」会探测连通性；设置会写进 `.xdl-settings.json`，下次启动还在。

## 命令行

```bash
# 单条推文
python3 xdl.py "https://x.com/user/status/123"

# 黑料网 archives 页（HLS）
python3 xdl.py "https://l4yh5.pelscmoa.cc/archives/115738/"

# 海角网 archives 页（免登录，永久站走本机代理）
python3 xdl.py --proxy http://127.0.0.1:7890 "https://www.hjw01.com/archives/193648/"

# 黄果短剧 archives 页（页面无直链，POST 换 m3u8，直连超时要代理）
python3 xdl.py --proxy http://127.0.0.1:7890 "https://huangguoai.com/archives/1211/"

# 黄果短剧分集页：下载全集，存到剧名子目录
python3 xdl.py --proxy http://127.0.0.1:7890 "https://huangguoai.com/video/2833"

# eve568：只贴播放页即可；u/n/s 失效时自动跑 xh/get_video_url.py
python3 xdl.py "http://pk.eve568.com/v/adult-long-video/play/6a3fa82dc427d0001bec92f1"

# eve568 搜索页批量下载（分类搜索或全局 /v/search）
python3 xdl.py "http://pk.eve568.com/v/adult-long-video/search?keyword=凪ひかる"
python3 xdl.py "http://pk.eve568.com/v/search?keyword=清原みゆう"

# 命令行直接贴名字，仍会按 eve568 全站搜索并下载全部结果
python3 xdl.py "三上悠亜"

# 界面里贴名字会先按所选渠道列出封面，勾选后再下。黄果下全集，eve568 下选中的片子

# 只要 720p
python3 xdl.py -q 720 "https://x.com/user/status/123"

# 批量
python3 xdl.py -f urls.txt -o ~/Movies/x

# 指定代理
python3 xdl.py --proxy http://127.0.0.1:7890 "https://x.com/user/status/123"

# 只看格式
python3 xdl.py --info "https://x.com/user/status/123"
```

文件名形如 `用户-推文ID-1440p.mp4`。已经下过的文件会跳过。

依赖：Python 3.9+。有 `yt-dlp` 更好，没有也能下。封面抽取需要本机 `ffmpeg`。海角网页面抓取需要 `pip3 install curl_cffi`（浏览器 TLS 伪装）。
