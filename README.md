# PPT Workbench

**简体中文** | [English](./README_EN.md)

本地账号托管、纯 HTTP 协议认证、安全加固与自动化流水线工作台。

## 核心特性

- **全局 0 循环分层架构（DAG）**：严格自顶向下单向依赖（`workbench -> engines -> adapters -> core`），由 `tests/test_architecture_boundaries.py` 通过 AST 守卫永久保障。
- **双执行面隔离**：高频登录、2FA 管理、Refresh Token 刷新、账号测活、额度/优惠/智商探测均运行在零 Playwright 依赖的纯协议层；仅强交互场景（新号注册、改密、浏览器授权回退）按需调度浏览器并发池。
- **SQLite WAL 本地存储**：采用 SQLite WAL 模式持久化账号、Session、任务与配置，支持并发读写与在线热备；全部运行态数据位于 `state_data/`、`artifacts/`、`data/`，与源码完全隔离且不进入版本库。
- **可配置端点与代理**：外部服务地址、代理目标及缓存目录均支持通过环境变量覆盖，无硬编码本地路径。

## 项目结构

```text
.
├── core/          # 零业务基础底座（模型、异常、路径、指纹、TOTP、HTTP 客户端等）
├── adapters/      # 外部通道适配器（代理链、邮箱收码、HeroSMS、Token 探测、IO 解析）
├── engines/       # 核心执行引擎（纯 HTTP 协议登录、浏览器注册与授权）
├── workbench/     # 应用工作台（api / services / jobs / protocol / browser / infra / storage）
├── web/           # 前端单页应用（Vite + React + TypeScript + Tailwind）
├── scripts/       # 质量门禁与自动化检查脚本
├── tests/         # 后端单元测试、公开版防泄漏守卫与 AST 架构边界测试
├── deploy.sh      # 一键部署与启停管理脚本（Linux / macOS / Git Bash）
├── deploy.bat     # 一键部署与启停管理脚本（Windows CMD）
├── 启动Web工作台.cmd  # Windows 快捷启动脚本（支持 --restart）
└── run_web.py     # 唯一后端启动入口
```

## 快速开始

### 方式一：一键部署（推荐）

**Windows（CMD / 双击）**：

```cmd
deploy.bat
```

常用运维子命令（Windows）：

```cmd
deploy.bat up -d --host 0.0.0.0 --port 18765   & rem 一键部署并后台运行
deploy.bat install --with-browser              & rem 仅安装依赖、构建前端并安装 Playwright Chromium
deploy.bat restart -d --rebuild                & rem 重建前端并在后台重启
deploy.bat status                              & rem 查看进程与健康状态
deploy.bat stop                                & rem 停止服务
deploy.bat check                               & rem 运行全量前后端质量门禁
```

**Linux / macOS / Git Bash**：

```bash
chmod +x deploy.sh
./deploy.sh
```

常用运维子命令（Linux / macOS）：

```bash
./deploy.sh up -d --host 0.0.0.0 --port 18765   # 一键部署并后台运行
./deploy.sh install --with-browser              # 仅安装依赖、构建前端并安装 Playwright Chromium
./deploy.sh restart -d --rebuild                # 重建前端并在后台重启
./deploy.sh status                              # 查看进程与健康状态
./deploy.sh stop                                # 停止服务
./deploy.sh check                               # 运行全量前后端质量门禁
```

### 方式二：手动安装（Windows PowerShell）

#### 1. 安装后端依赖

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

#### 2. 构建前端资源

首次运行或修改前端代码后执行：

```powershell
Set-Location web
npm install
npm run build
```

#### 3. 启动工作台

```powershell
.\.venv\Scripts\python.exe run_web.py
```

如需指定监听端口（默认 `18765`）：

```powershell
.\.venv\Scripts\python.exe run_web.py --port 18766
```

也可直接双击根目录的 `启动Web工作台.cmd`；如需重启覆盖旧进程，执行 `启动Web工作台.cmd restart` 或 `启动Web工作台.cmd --restart`。

#### 4. 运行全量质量门禁

```powershell
powershell -ExecutionPolicy Bypass -File scripts\check.ps1
```

门禁自动执行三项检查：
1. 全仓 Python 零 `SyntaxWarning` 编译校验；
2. 全部后端单元测试、公开版合规守卫与 AST 架构边界守卫；
3. 前端 TypeScript 类型检查与 Vitest 单元测试。

## 常用环境变量

| 环境变量 | 说明 |
| --- | --- |
| `VITE_API_TARGET` | 前端开发模式代理的后端地址（默认 `http://127.0.0.1:18765`） |
| `HERO_SMS_BASE_URL` | 自定义接码平台基础接口地址 |

## 免责协议

请在使用本项目前仔细阅读并充分理解以下条款。下载、克隆、编译、运行、修改或以任何形式使用本项目代码，即视为您已阅读、理解并同意接受本免责协议的全部内容：

1. **用途限制**：本项目仅面向软件架构研究、HTTP 协议分析、前端工程实践与个人本地合规测试目的开源，**严禁**用于任何违反适用法律法规、侵犯第三方合法权益、未授权访问系统、批量恶意注册、规避平台风控或从事商业灰黑产的行为。
2. **风险自担**：本项目按“现状（AS IS）”提供，不附带任何明示或暗示的担保（包括但不限于适销性、特定用途适用性及不侵权担保）。因使用、误用或无法使用本项目而引发的任何直接或间接损失、账号封禁、数据损坏、经济损失或法律纠纷，均由使用者自行承担全部责任，项目作者及贡献者不承担任何法律及连带责任。
3. **第三方合规**：使用者在使用本项目对接任何第三方网站、接口或服务时，须自行确保行为完全符合相关服务提供商的服务条款（ToS）、隐私政策及所在司法管辖区的法律法规。
4. **数据与安全责任**：本项目的配置、密钥、凭证与运行数据均由使用者自行部署与保管，作者不收集任何使用者数据，亦不对因使用者配置不当或凭证泄露造成的后果负责。
5. **权利主张与移除**：本项目不隶属、未获得任何第三方平台的官方授权或背书。如相关权利人认为本仓库内容存在不妥或侵权情形，请通过仓库 Issue 联系维护者，核实后将及时处理或移除。
