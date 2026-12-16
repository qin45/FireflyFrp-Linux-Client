# FireflyFrp Linux 客户端

[English](README.md) | [简体中文](README_zh.md)

FireflyFrp（萤火内网穿透）Linux 原生客户端，包含 **CLI（命令行 + 守护进程）** 和 **GTK4 图形界面** 两个前端，功能与 Windows 客户端基本一致。

- 登录 / 注册 / 自动登录 / 保存登录状态 / 退出登录
- 查看用户名、剩余流量、总配额、限速、并发上限
- 隧道列表（TCP / UDP / HTTP / HTTPS），状态显示（在线、已关闭、启动中、其他客户端、流量耗尽、断开）
- 启动 / 停止 / 接管 / 创建 / 编辑（名称、本地 IP、端口）/ 删除隧道
- 流量耗尽自动关闭隧道并提示；账号被禁用（403）自动退出登录并提示
- HTTPS 证书校验：不可信证书（如自签证书）会提示确认，信任后记住 SHA-256 指纹；也可在配置文件中预置证书
- 映射地址在线后可点击复制，并弹出提示
- 浅色 / 深色 / 跟随系统主题（GUI）

## 相关仓库

- 服务端：<https://github.com/qin45/FireflyFrp-Server>
- Windows 客户端：<https://github.com/qin45/FireflyFrp-Client>
- Android 客户端：<https://github.com/qin45/FireflyFrp-Andriod-Client>
- 修改版 frp 内核（frps/frpc 源码）：<https://github.com/qin45/FireflyFrp-Core>

## 架构

CLI 和 GUI 都通过 Unix socket 与用户级守护进程通信，守护进程负责：

- 保存会话（自动恢复登录）、轮询 `/api/v1/user`
- 管理每个隧道对应的 `frpc` 进程
- 流量耗尽自动停止本机隧道、账号禁用/会话失效时清理会话

因此关闭终端或关闭 GUI 窗口后，守护进程中的隧道会继续运行，直到执行 `logout`、`stop` 或停止守护进程。

## 安装

### Debian / Ubuntu

```bash
# 只安装图形界面（独立包，不依赖 fireflyfrp-cli）
sudo dpkg -i fireflyfrp-gui_1.0.0_amd64.deb
sudo apt-get -f install   # 如有缺少依赖

# 或只安装命令行版本
sudo dpkg -i fireflyfrp-cli_1.0.0_amd64.deb

# 两个都安装也可以（两者文件互不冲突）
sudo dpkg -i fireflyfrp-cli_1.0.0_amd64.deb fireflyfrp-gui_1.0.0_amd64.deb
```

- `fireflyfrp-cli`：命令行客户端、守护进程、内置 `frpc`、systemd 用户服务、`/etc/fireflyfrp/client.config.json` 默认配置
- `fireflyfrp-gui`：**独立包**，自带核心模块、守护进程和 `frpc`，安装在 `/usr/lib/fireflyfrp-gui/`，不依赖 `fireflyfrp-cli`；包含 GTK4 界面、桌面图标和菜单项

### Red Hat / Fedora / Rocky

```bash
# 独立 GUI 包
sudo dnf install ./fireflyfrp-gui-1.0.0-1.*.x86_64.rpm
# 或 CLI 包
sudo dnf install ./fireflyfrp-cli-1.0.0-1.*.x86_64.rpm
```

GUI 运行依赖：`python3-gi`、`gir1.2-gtk-4.0`、`gir1.2-adw-1`（RPM：`python3-gobject`、`gtk4`、`libadwaita`）。

### 从源码运行（开发）

```bash
cd FireflyFrp-Linux-Client
PYTHONPATH=src python3 -m fireflyfrp.cli version
PYTHONPATH=src python3 -m fireflyfrp.gui
```

需要 Python 3.11+；CLI 仅依赖标准库，GUI 需要 GTK4 + libadwaita 的 PyGObject 绑定。

## CLI 用法 `fireflyfrp-cli`

首次执行任意命令会自动拉起守护进程（`$XDG_RUNTIME_DIR/fireflyfrp/daemon.sock`）。

```bash
# 注册并登录（密码不传时交互输入）
fireflyfrp-cli register -u alice

# 登录；--server 可在服务端地址未锁定时指定
fireflyfrp-cli login -s https://api.example.com -u alice

# 查看状态（用户名、流量、限速）和隧道列表
fireflyfrp-cli status
fireflyfrp-cli list
fireflyfrp-cli list --json

# 创建隧道
fireflyfrp-cli create --type tcp --name ssh --local-ip 127.0.0.1 --local-port 22

# 启动 / 停止 / 接管（参数可以是名称或 ID）
fireflyfrp-cli start ssh
fireflyfrp-cli stop ssh
fireflyfrp-cli takeover ssh

# 编辑（只改名称不会影响运行中的隧道；改本地 IP/端口会轮换令牌并重启）
fireflyfrp-cli edit ssh --name ssh2 --local-port 2222
fireflyfrp-cli edit ssh2 --local-ip 10.0.0.5

# 删除
fireflyfrp-cli delete ssh2 -y

# 修改密码（成功后所有会话失效，需要重新登录）
fireflyfrp-cli password

# 预置信任 HTTPS 证书（文件路径或 SHA-256 指纹）
fireflyfrp-cli trust ./server.crt
fireflyfrp-cli trust sha256:AB:CD:...

# 退出登录 / 守护进程控制
fireflyfrp-cli logout
fireflyfrp-cli daemon            # 确保守护进程运行
fireflyfrp-cli daemon --stop     # 停止守护进程（停止所有本机隧道）
fireflyfrp-cli daemon --foreground  # 前台运行，便于调试
```

- 启动时若本机没有隧道配置或隧道正在其他客户端运行，会提示确认是否轮换令牌；`--force` 可跳过确认。
- 遇到不可信证书时，CLI 会显示证书信息并询问是否信任。
- 所有命令支持 `--json` 输出 JSON。

### systemd 用户服务（可选）

`fireflyfrp-cli` 包安装了 `/usr/lib/systemd/user/fireflyfrp.service`，默认不启用：

```bash
systemctl --user enable --now fireflyfrp
systemctl --user status fireflyfrp
```

## GUI 用法

运行 `fireflyfrp` 或在应用菜单中打开 **FireflyFrp（萤火内网穿透）**。

- 登录页：服务端地址（`lockServerUrl` 为 true 时隐藏）、用户名、密码、保存登录状态；支持切换注册模式。
- 主界面：顶部显示隧道 / 用户名和“新建隧道 / 刷新 / 更多”；统计面板显示剩余流量、限速、并发上限；隧道卡片以网格展示。
- 卡片：开关启停、状态、本地目标、映射地址（在线后可点击复制并显示 Toast）、流量、编辑 / 删除 / 接管。
- 更多菜单：修改密码、浅色/深色模式、检查更新、开源软件许可证、退出登录。
- 关闭窗口只退出 GUI，守护进程和本机隧道继续运行；需要停止隧道时使用卡片开关、更多 → 退出登录，或执行 `fireflyfrp-cli daemon --stop`（仅安装 GUI 时也可用 `python3 -m fireflyfrp.cli daemon --stop`，包内自带）。
- 如果 GUI 启动失败，错误会写入 `~/.local/share/fireflyfrp/logs/gui.log`（缺少 GTK4 依赖时还会尝试用 `zenity`/`kdialog` 弹窗提示）。在 WSL/WSLg 中会自动使用 cairo 软件渲染，避免窗口空白。

## 配置文件

用户配置：`${XDG_CONFIG_HOME:-~/.config}/fireflyfrp/client.config.json`（不存在时读取 `/etc/fireflyfrp/client.config.json`）。

```json
{
  "serverUrl": "",
  "lockServerUrl": false,
  "frpcPath": "",
  "pollIntervalSeconds": 3,
  "requestTimeoutSeconds": 10,
  "useSystemProxy": true,
  "trustedCertificates": []
}
```

| 字段 | 说明 |
|---|---|
| `serverUrl` | 用户服务 API 地址，如 `https://api.example.com` |
| `lockServerUrl` | 为 `true` 且 `serverUrl` 非空时锁定服务端地址，登录页隐藏地址输入 |
| `frpcPath` | 自定义 `frpc` 路径；为空时使用 `/usr/lib/fireflyfrp/frpc` |
| `pollIntervalSeconds` | 守护进程轮询间隔（秒） |
| `requestTimeoutSeconds` | API 请求超时（秒） |
| `useSystemProxy` | 是否使用环境变量 `http_proxy`/`https_proxy` |
| `trustedCertificates` | 预置信任的证书文件路径（相对配置文件目录）或 SHA-256 指纹列表 |

### 数据目录（权限 0600 的令牌文件）

```
${XDG_DATA_HOME:-~/.local/share}/fireflyfrp/
  settings.json                # 上次服务端/用户名、主题
  accounts/<accountKey>/auth.json   # 登录令牌（0600）
  tunnels/<tunnelId>.toml      # 本机保存的 frpc 配置（0600）
  trusted-certs.json           # 已信任证书信息
  logs/                        # frpc 日志
${XDG_RUNTIME_DIR}/fireflyfrp/
  daemon.sock                  # 守护进程 socket（0600）
  run/<tunnelId>.toml          # 运行时 frpc 配置（停止/退出时删除）
```

### HTTPS 证书信任

默认使用系统 CA 校验证书。遇到不可信证书时：

- CLI：显示主机、主题、颁发者、SHA-256 和问题，询问“是否信任此证书并继续？”
- GUI：弹出证书确认对话框，点击“信任并继续”
- 信任后写入 `trusted-certs.json`，后续连接自动信任该证书
- 可提前通过 `client.config.json` 的 `trustedCertificates` 或 `fireflyfrp-cli trust` 预置

## 构建

### 编译 Linux frpc

```bash
# 在 Windows Git Bash 或 Linux 中执行（需要 Go 和 FireflyFrp-Core 源码）
scripts/build-frpc.sh
# 输出 vendor/frpc-linux-amd64
```

### 构建 Debian / RPM 包

```bash
# 生成 staging 目录 build/rootfs/{cli,gui}
packaging/stage.sh

# Debian/Ubuntu（需要 dpkg-deb）
packaging/build-deb.sh
# 输出 dist/fireflyfrp-cli_1.0.0_amd64.deb、dist/fireflyfrp-gui_1.0.0_amd64.deb（独立包）

# Red Hat 系（需要 rpmbuild，例如 sudo apt install rpm）
packaging/build-rpm.sh
# 输出 dist/fireflyfrp-cli-1.0.0-1.*.x86_64.rpm、dist/fireflyfrp-gui-1.0.0-1.*.x86_64.rpm（独立包）
```

## 测试

```bash
make test
# 或
PYTHONPATH=src:. python3 -m unittest discover -s tests
```

测试覆盖配置、错误本地化、令牌 0600 存储、证书信任存储、frpc 配置合成、守护进程流程（登录/创建/启动/编辑/停止/删除、流量耗尽、禁用账号、会话恢复）、Unix socket 协议以及基于假后端的 CLI 端到端流程。

## 许可证

- 客户端自有代码：MIT（见 `LICENSE`）
- 内置的 `frpc`：基于 frp 0.72.0 的 FireflyFrp 修改版（源码 <https://github.com/qin45/FireflyFrp-Core>），Apache License 2.0（见 `licenses/Apache-2.0.txt` 和 `THIRD_PARTY_NOTICES.md`）
