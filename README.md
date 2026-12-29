# 全设备与 AI 集群中控台

在同一处查看设备负载、后台任务、模型路由和服务状态。项目包含浏览器界面、Python 后端、macOS 外壳和任务互斥工具。首次检查可以使用本地测试数据，无需连接设备。

## 从哪里开始

| 入口 | 能做什么 |
| --- | --- |
| `frontend/index.html` 和 `frontend/v2/` | 查看两代控制台、设备信息、任务和模型比较界面 |
| `backend/server.py` | 提供本地网页、接口、状态采集和动作分发 |
| `backend/agent_task_guard.py` | 按路径登记任务占用，阻止两个执行者同时改写同一目录及其子目录 |
| `backend/mini_transport.py` 和 `backend/mini_probe.py` | 管理对端连接和状态探测 |
| `macos_app/` 和 `scripts/build_macos_app.sh` | macOS 原生窗口及打包脚本 |
| `integrations/` | 任务观察器、模型网关的版本记录和上游许可说明 |

## 先验证，再连接设备

开发环境使用 Python 3.13、Node.js 22 和 npm。在仓库根目录安装锁定的前端测试依赖。

```sh
npm ci --ignore-scripts --no-audit --no-fund
node --test tests/test_*.cjs
```

若没有指定浏览器，浏览器专用用例会跳过。已安装 Google Chrome 的 macOS 可用下列方式启用它们。浏览器测试使用合成设备与拦截的接口响应。

```sh
FLEET_PLAYWRIGHT_MODULE="$PWD/node_modules/playwright" \
FLEET_CHROME_EXECUTABLE="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
node --test tests/test_cockpit_curation.cjs
```

以下检查覆盖文本脱敏、设置校验、清单扫描、拓扑和评测界面使用的数据。建议在临时用户目录运行，避免读写日常配置。

```sh
(
  export HOME="$(mktemp -d)"
  for suite in magpie_privacy_masking otp_and_night_quiet skill_inventory topology_registry personal_benchmark_studio
  do
    python3 -IB -m unittest discover -s tests -p "test_$suite.py" || exit 1
  done
)
```

`tests/fixtures/public-comparison.json` 仅用于测试。它保留公开模型榜单的来源和指标，包含 Artificial Analysis、PPTArena、StarZero、AgentClash、SWE-bench 和 Terminal-Bench 数据。其中的 `work` 指公开任务评测。测试自行生成临时模型目录，无需读取个人调用记录。样例对应采集时点，不能代表实时排名。

完整发布检查还涉及本机软件、网关、模型目录、服务及平台依赖。请先阅读 `scripts/test-release.sh` 和 `requirements-dev.txt`。Python 中的图像处理和部分 HTTPS 工具可选用 Pillow 与 certifi。

## 本机接入

启动后端会同时启动采样、策略检查及若干后台控制器。请在可控环境中检查各模块的配置、设备权限和端口占用，再运行。网页服务入口是 `backend/server.py`。默认端口为 `20002`，可以用 `--host 127.0.0.1 --port 20002 --gateway-mode disabled` 将监听限制在本机并关闭内嵌模型转发。

- `FLEET_WORKSPACE` 指定任务互斥工具的工作区根目录。任务占用文件只保存在本机。
- `fleet-peer` 以及带后缀的 SSH 别名和 `192.0.2.0/24` 中的地址是示例。请按实际网络在本地设置对端、转发和探测地址。没有配对时，部分采集结果会显示不可用。
- `FLEET_NOTIFICATION_TARGET`、`FLEET_PEER_HERMES` 和 `FLEET_OAUTH_CLIENT_ID` 按需在本机设置。通知、登录、模型路由和硬件控制都需要对应的本地环境。`config/model-failover.json` 中的提供方编号也是示例。
- `config/` 里的真实评测快照需要按本地环境重新生成。检查 `scripts/refresh_benchmark_edition.py` 及其数据源后再执行。请勿将个人请求日志、设备清单、会话、密钥、认证数据库或历史备份加入仓库。
- 预编译模型网关未随源码提交。`integrations/model-gateway*/` 保留来源、版本和许可文件。需要时可按 `scripts/build_model_gateway.sh` 的参数说明构建。

复制到新电脑后，请分别验收对端连通性、实际设备操作、系统授权和 macOS 打包。
