<p align="center">
  <img src="frontend/assets/logo.webp" alt="Xbox 360 Local Store logo" width="220">
</p>

# Xbox 360 Local Store

**[English](README.md)** | **[Русский](README.ru.md)** | **[Українська](README.uk.md)**

一个自托管的 Web 应用，用于在局域网内管理已破解 Xbox 360（RGH/JTAG）上的游戏。
它扫描服务器上的游戏库，以类似商店的界面展示封面，通过 FTP 将游戏安装到主机
（自动将 ISO 转换为 GOD 格式），并与 Aurora 自制系统同步封面和元数据。

可以把它理解为你的本地 Xbox 商店：服务器保存游戏库，主机是客户端，
一切都留在你的局域网内。

<p align="center">
  <img src="screenshots/library.jpg" alt="游戏库" width="32%">
  <img src="screenshots/console.jpg" alt="主机上" width="32%">
  <img src="screenshots/game.jpg" alt="游戏详情页" width="32%">
</p>

## 功能特性

- **游戏库浏览** — 网格或列表视图、搜索、按类型推荐「相似游戏」
- **游戏详情页** — 封面（front/back/spine 盒装预览）、背景图、Logo、
  截图灯箱轮播、简介、语言标签
- **一键安装** — ISO 在服务器上转换为 GOD
  （[iso2god-rs](https://github.com/iliazeus/iso2god-rs)，无需 Wine），
  通过 FTP 上传并显示实时进度条；GOD 文件夹直接复制
- **「主机上」标签页** — 浏览已安装游戏、删除、将游戏从主机复制回服务器
- **Aurora 图片同步** — 封面/背景/图标/横幅/截图自动转换为 Aurora
  `.asset` 格式并在安装后自动上传
- **多语言界面** — 俄语、英语、中文、乌克兰语；[轻松添加新语言](#界面翻译)
- **可自定义品牌** — 标题文字、背景图（内置或自行上传）、自定义 Logo
- **首次启动向导** — 在界面中配置主机连接和游戏库路径

## 系统要求

- 已破解（**RGH/JTAG**）的 Xbox 360，运行 **Aurora**（或 Freestyle Dash）
  并启用 FTP
- 同一局域网内任意装有 **Docker** 的主机（Linux 服务器、NAS、树莓派……）
- 磁盘空间：游戏库本身 + 每次 ISO 转换约 8 GB 临时空间

已验证的配置：Debian/Ubuntu 服务器 + Docker 24+，Xbox 360（RGH）+ Aurora，
游戏安装到 `Hdd1:\Content\0000000000000000`，游戏库文件夹通过
Nextcloud/SMB 共享（这样也可以通过浏览器上传游戏）。

## 快速开始（Docker）

1. 将 `.env.example` 复制为 `.env` 并编辑：

```env
# 服务器上游戏库的路径（必填）
GAMES_LIBRARY=/mnt/storage/games/xbox360

# Xbox 360 主机（Aurora/FSD 的 FTP）
CONSOLE_HOST=192.168.1.50
CONSOLE_FTP_PORT=21
FTP_USER=xbox
FTP_PASSWORD=xbox

# 可选
THEGAMESDB_API_KEY=
TEMP_DIR=./tmp
CONFIG_DIR=./config
```

2. 启动：

```bash
docker compose up -d
```

3. 打开 `http://<服务器IP>:8888` — 首次启动向导会要求填写主机地址和
   游戏库路径。API 文档（Swagger UI）：`/docs`。

> 请将主机上的游戏文件夹（`/Hdd1/Content/0000000000000000` 或
> `/Hdd1/Games`）添加到 Aurora/FSD 的扫描路径中，以便主机识别已安装的游戏。

### 使用 Docker Hub 预构建镜像

最快的方式 — 无需克隆或构建。镜像
[lnukem/xbox-360-local-store](https://hub.docker.com/r/lnukem/xbox-360-local-store)：

```yaml
services:
  xbox-360-local-store:
    image: lnukem/xbox-360-local-store:latest
    # ...ports/environment/volumes 与 docker-compose.yml 相同
```

### Kubernetes

现成的清单位于 `k8s/`（Kustomize）：

```bash
# 1. 编辑 k8s/pv-games.yaml（NFS 服务器与游戏库路径）、
#    k8s/deployment.yaml（CONSOLE_HOST）和 k8s/ingress.yaml（域名）。
# 2. 在本地创建包含真实值的 Secret（请勿提交到 git）：
kubectl apply -f k8s/secret.yaml
# 3. 部署：
kubectl apply -k k8s/
```

包含内容：`Deployment`（1 个副本，`Recreate`，基于 `/healthz` 的探针）、
`Service` + `Ingress`、用于游戏库的 NFS `PersistentVolume`、用于设置的
小型 PVC、用于转换临时文件的 `emptyDir`。FTP 密码和 TheGamesDB 密钥通过
`Secret` 传递。应用按设计为单副本（内存任务注册表、主机 FTP 限制）。

> 基于 Docker socket 的 Nextcloud 重新索引（从主机下载游戏时使用）
> 在 k8s 中不可用，会被静默跳过 — Nextcloud 会按自己的计划索引文件夹。

### 环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `GAMES_LIBRARY` | `./games` | 宿主机游戏库路径（volume） |
| `CONSOLE_HOST` | `192.168.1.50` | 主机 IP 地址 |
| `CONSOLE_FTP_PORT` | `21` | 主机 FTP 端口 |
| `FTP_USER` / `FTP_PASSWORD` | `xbox` / `xbox` | FTP 凭据（Aurora/FSD） |
| `THEGAMESDB_API_KEY` | — | [thegamesdb.net](https://thegamesdb.net/) 免费 API 密钥，用于封面搜索 |
| `TEMP_DIR` | `./tmp` | 宿主机转换临时文件目录 |
| `CONFIG_DIR` | `./config` | 宿主机配置和日志目录 |

环境变量优先级高于界面中的设置。FTP 密码不会写入日志，在 API 中会被掩码。

## 游戏库结构

`GAMES_LIBRARY` 中的每个文件夹代表一款游戏：

```
games/
├── Halo 3/
│   ├── halo3.iso            # ISO — 安装时转换为 GOD
│   ├── game.yml             # 可选元数据
│   └── covers/
│       ├── front.jpg        # 封面
│       └── screen1.jpg      # 截图
└── Forza Horizon/
    └── 4D5309C9/            # 已是 GOD 格式 — 直接安装
        └── 00007000/
            └── ...
```

如果没有 `game.yml`，标题取自文件夹名称，封面会从 TheGamesDB 获取
（需配置 API 密钥）并缓存到 `covers/`。

### game.yml 格式

```yaml
name: "Halo 3"                  # 游戏标题
title_id: "4D5307E6"            # TitleID（8 位十六进制）— 当文件夹中没有
                                # hex 子文件夹时用于 Aurora 同步
release_date: "2007-09-25"      # 发售日期
developer: "Bungie"             # 开发商
publisher: "Microsoft"          # 发行商
genre: "First-person shooter"   # 类型（用于「相似游戏」推荐）
age_rating: "16+"               # 年龄分级
description: "..."              # 简介
players: "1-4"                  # 玩家人数
localization:                   # 游戏语言（可选，任意代码）
  text: en                      #   文本语言
  sound: en                     #   配音语言
covers_path: "covers"           # 封面和截图文件夹
                                #（默认：游戏文件夹内的 covers）
```

`covers/` 文件夹内的文件名：
- `front.*`（或 `cover.*`、`boxart.*`）— 封面，标准尺寸 **575×800**
- `bg.*`（或 `background.*`、`fanart.*`）— 详情页背景图
- `logo.*`（或 `clearlogo.*`）— 游戏 Logo
- `back.*`、`spine.*` — 可选的盒底和书脊（用于 Aurora 盒装图
  和详情页的 3D 盒装预览）
- 其他图片 — 截图（详情页中以灯箱轮播显示）

> 仓库中的 `covers_psd/` 文件夹包含 Photoshop 模板
> （`front.psd` 575×800、`back.psd`）— 方便制作自己的封面。

## Aurora 同步

安装游戏时，`covers/` 中的图片会自动转换为 Aurora 格式
（`.asset`：封面 900×600、背景 1280×720、图标 64×64、横幅 420×95、
最多 20 张截图）并上传到 `Data/GameData/<TitleID>_<dbid>/`。
如果游戏尚未被 Aurora 扫描，服务器最多等待 10 分钟 — 只需在 Aurora 中
按「重新扫描」即可。

元数据（标题、简介、开发商、日期、类型）存储在 Aurora 锁定的
`content.db` 中，因此会被放入标准导入文件夹
`Aurora/User/Import/<TitleID>/` — 在 Aurora 中执行一次
**Start → 设置 → Assets → Import** 即可应用（一次导入所有待处理游戏）。
`game.yml` 中的类型会映射到 Aurora 固定的英文类型列表。

「主机上」游戏页面有「发送图片到 Aurora」按钮 — 更换封面或 `game.yml` 后
可对已安装游戏重新同步。

## 设置

所有设置均可在「设置」标签页中修改，保存在 `config/config.json`：
主机连接、游戏库路径、界面语言、品牌（标题文字、背景 — 两张内置图
或自行上传、自定义 Logo）。

## 界面翻译

界面自带俄语、英语、中文和乌克兰语。界面字符串位于 `frontend/locales/<代码>.json`，
服务器消息（任务状态、错误）位于 `backend/locales/<代码>.json` — 均为简单的
`"键": "字符串"` 字典。

添加新语言：

1. 将 `frontend/locales/en.json` 复制为 `frontend/locales/<代码>.json`
   （例如 `de.json`）并翻译内容。请勿修改键名和 `{name}` 形式的占位符。
   同样将 `backend/locales/en.json` 复制为 `backend/locales/<代码>.json`。
2. 在 `frontend/app.js` 开头的 `AVAILABLE_LANGS` 中添加语言代码。
3. 在 `frontend/index.html` 的语言下拉框（设置页和首次启动向导）中
   添加 `<option value="<代码>">`。
4. 可选：在 `app.js` 的 `DATE_LOCALES` 中添加日期格式。

所有语言文件的键集合必须一致；缺失的键会回退到俄语。
欢迎提交翻译的 Pull Request！

## 不使用 Docker 运行（例如在 Windows 上）

```bash
pip install -r backend/requirements-dev.txt
uvicorn backend.main:app --reload --port 8888
```

将 `GAMES_PATH` 指向任意本地文件夹（Windows 路径如 `E:\Nextcloud_Xbox360`
也可以）。注意：ISO → GOD 转换需要 `iso2god` 二进制文件（已内置在
Docker 镜像中）；在裸机上请自行安装
[iso2god-rs](https://github.com/iliazeus/iso2god-rs)。

## 开发

```bash
pip install -r backend/requirements-dev.txt
uvicorn backend.main:app --reload --port 8888
pytest backend/
```

## 项目结构

```
├── backend/
│   ├── main.py                  # FastAPI 应用
│   ├── models.py                # Pydantic 模型
│   ├── config.py                # 配置（config.json + 环境变量）
│   ├── services/
│   │   ├── ftp_service.py       # FTP 上传/删除/列表
│   │   ├── game_service.py      # 游戏库扫描
│   │   ├── converter_service.py # ISO → GOD 转换（iso2god-rs）
│   │   ├── aurora_sync.py       # Aurora .asset 图片同步
│   │   ├── metadata_service.py  # game.yml 与 TheGamesDB
│   │   └── task_service.py      # 后台任务与进度
│   ├── routers/
│   │   ├── games.py             # 游戏与任务路由
│   │   └── settings.py          # 设置路由
│   └── tests/
├── frontend/                    # index.html、app.js、styles.css、locales/
├── Dockerfile
└── docker-compose.yml
```

日志写入 `logs/app.log` 和容器标准输出。
