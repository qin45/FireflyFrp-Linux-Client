# Third-Party Notices

## frp / frpc（修改版）

`vendor/frpc-linux-amd64`（安装后为 `/usr/lib/fireflyfrp/frpc` 或独立 GUI 包中的 `/usr/lib/fireflyfrp-gui/frpc`）来自 frp 项目，并使用 **FireflyFrp 修改版 frpc**：

- 上游项目：<https://github.com/fatedier/frp>
- 上游版本：0.72.0
- 修改版源码：<https://github.com/qin45/FireflyFrp-Core>（分支 `feat/live-traffic-kick`）
- 许可证：Apache License 2.0
- 完整许可证：[licenses/Apache-2.0.txt](licenses/Apache-2.0.txt)（安装后位于 `/usr/share/licenses/fireflyfrp-cli/` 或 `/usr/share/licenses/fireflyfrp-gui/`）
- 版权：frp 原始代码版权归 frp Authors 所有；FireflyFrp 的修改部分按同一 Apache-2.0 许可证分发

对 frpc 的修改：

- `client/control_session.go`：服务器明确拒绝登录（隧道令牌失效、流量耗尽、账号禁用等）时返回 `LoginRejectedError`，与普通网络错误区分。
- `client/service.go`：开启 `loginFailExit` 时，重连阶段遇到服务器拒绝登录会结束服务并退出 frpc，不再无限重试。这样在“接管”隧道或服务端踢出后，旧客户端上的 frpc 会退出并断开。

完整修改说明见 FireflyFrp-Core 仓库的 `FIREFLYFRP_MODIFICATIONS.md`。

FireflyFrp Linux 客户端自身代码使用仓库根部的 MIT 许可证。
