<div align="center">

<img src="assets/app_icon.png" alt="Invoice Verifier Logo" width="112" />

# 国家税务局发票自动查验工具

**Invoice Verifier Desktop**

<br>

<div>
  <img alt="Python" src="https://img.shields.io/badge/Python-3.10%2B-%233776AB?style=flat-square&logo=python&logoColor=white">
  <img alt="Platform" src="https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D4?style=flat-square&logo=windows&logoColor=white">
  <img alt="UI" src="https://img.shields.io/badge/UI-PySide6%20Fluent-0EA5E9?style=flat-square">
  <img alt="OCR" src="https://img.shields.io/badge/OCR-PP--OCRv5%20ONNX%20(%E2%89%A594%25)-16A34A?style=flat-square">
</div>
<div>
  <a href="https://github.com/q43353646/InvoiceVerifier/releases/latest">
    <img alt="Release" src="https://img.shields.io/github/v/release/q43353646/InvoiceVerifier?style=flat-square&label=Release">
  </a>
  <a href="https://github.com/q43353646/InvoiceVerifier/releases/latest">
    <img alt="Downloads" src="https://img.shields.io/github/downloads/q43353646/InvoiceVerifier/total?style=flat-square&label=Downloads">
  </a>
  <a href="https://github.com/q43353646/InvoiceVerifier/stargazers">
    <img alt="Stars" src="https://img.shields.io/github/stars/q43353646/InvoiceVerifier?style=social">
  </a>
</div>

<br>

Windows 11 浅色 Fluent 风格 · 本地全自动电子发票验真、汇总台账与归档桌面工具

### [前往 Releases 下载最新 Windows 便携版](https://github.com/q43353646/InvoiceVerifier/releases/latest)

项目仓库：[https://github.com/q43353646/InvoiceVerifier](https://github.com/q43353646/InvoiceVerifier)

<br>

<img src="assets/example.png" alt="国家税务局发票自动查验工具主界面" width="900" />

</div>

---

**Invoice Verifier Desktop** 支持递归扫描本地多级目录中的电子发票（**PDF / OFD / XML** 与图片扫描件），驱动真实浏览器访问**国家税务总局全国增值税发票查验平台**完成全自动查验与验证码识别，最终输出结构清晰的**查验结果 PDF**、唯一一份**总 Excel 汇总台账**，并支持可选的**一键改名归档（`日期-金额`）**。

> **速度参考**：默认保持浏览器前台运行，实测约 **4 秒 / 张**；若在设置中切为最小化至任务栏后台运行，受系统渲染节流影响约 **17 秒 / 张**。

---

## 核心特性 Features

| 特性模块 | 说明 |
| :--- | :--- |
| **便携免安装** | Releases 提供独立打包的 Windows 便携版（`InvoiceVerifier-win64.zip`），解压即可双击运行，无需安装 Python 或配置浏览器环境。 |
| **本地高准 OCR** | 默认启用 **ONNX 小模型识别**（PP-OCRv5 ONNX），基于约 **1.2 万张**真实验证码样本微调训练，**1,000 张新样本测试集命中 942 张（准确率超 94%）**，零费用纯离线运行。 |
| **模型与隐私保护** | 便携版内置模型经 AES-256-GCM 加密与原生二进制引擎封装在 `_internal` 内，运行时仅在内存解码不落盘临时文件；程序**不内置任何第三方 API Key**。 |
| **深色模式兼容** | 全局锁定 Windows 11 浅色 Fluent 调色板，无论系统处于浅色或深色主题，表格与弹窗文字均清晰可读。 |
| **人工兜底弹窗** | 单张发票连续 3 次自动识别失败时，自动弹出置顶人工验证码窗口，输入回车即可无缝继续。 |
| **递归扫描与镜像输出** | 支持任意层级子文件夹递归扫描（自动跳过 `查验输出` 目录），输出结果严格镜像原相对目录结构。 |
| **一键改名归档** | 可选勾选（默认关闭），**严格保留原发票不动**，复制并成对重命名为 `YYYYMMDD-金额` 与 `_查验`，同目录重名自动追加 `_2`、`_3` 防覆盖。 |
| **总台账与耗时统计** | 仅生成 1 份 `查验汇总台账.xlsx`，包含「发票查验汇总」（记录填入方式、单张耗时、来源文件夹、归档新文件名）与「按文件夹汇总」双工作表；底部实时展示总用时。 |
| **网页繁忙自动退避** | 自动识别「访问过于频繁」「系统繁忙」「502/503/504」等异常弹窗，关闭后进入 **90 秒可中断倒计时** 并自动重试（单张最多 3 次）。 |
| **断点续跑与失败重跑** | 已完成记录实时持久化至 `state.json`，中途停止或重启自动跳过已完成项；失败项可一键 **仅重跑失败项**。 |

---

## 快速开始 Installation

### 方式一：下载 Windows 便携版（推荐，免配环境）

1. 前往 **[GitHub Releases 最新版本](https://github.com/q43353646/InvoiceVerifier/releases/latest)** 下载 **`InvoiceVerifier-win64.zip`**。
2. 将压缩包**完整解压**到本地目录（**切勿单独拖出 `InvoiceVerifier.exe`**，它依赖同级的 `_internal` 与 `assets` 目录）。
3. 双击 **`InvoiceVerifier.exe`** 即可启动使用。

### 方式二：源码运行（开发者）

<details>
<summary><b>展开查看 Windows / macOS / Linux 源码启动步骤</b></summary>

<br>

- **Windows**：安装 Python 3.10+（勾选 `Add Python to PATH`），双击根目录 `start_windows.bat`，脚本会自动创建 `.venv` 虚拟环境、安装依赖并拉起桌面界面。
- **macOS / Linux**：
  ```bash
  chmod +x start_mac_linux.sh
  ./start_mac_linux.sh
  ```
- **说明**：公开源码仓库不含私有训练权重与构建私钥。源码运行可直接切换为「视觉大模型 API」或「人工输入」模式，也可将自训练模型放入本地 `models/` 目录后运行。

</details>

---

## 使用步骤 Usage

1. **选择目录**  
   点击 **浏览...** 选择存放电子发票的「发票文件夹」（自动记忆上次路径，支持多级子文件夹递归扫描）。  
   「结果输出目录」自动锁定为 `<发票文件夹>\查验输出`（只读不可修改），查验完成后点击 **打开目录** 即可直达。

2. **扫描解析**  
   点击 **1. 扫描解析发票**，软件自动提取各子文件夹内电子发票的查验要素；无文本层的扫描件会自动尝试二维码识别或提示跳过/平台导入。

3. **开始批量查验**  
   点击 **2. 开始批量查验**，程序默认前台打开浏览器逐张自动查验（约 4 秒/张）：
   - 默认走本地 **ONNX 小模型识别**，无需联网调第三方识别接口；
   - 遇到网页繁忙/限流自动关弹窗并等待 **90 秒**（支持随时点击 **停止** 中断），单张最多重试 3 次，仍失败标记为 `失败（网页繁忙）`；
   - 全部结束后如有个别波动失败项，直接点击 **仅重跑失败项** 补跑。

4. **可选：一键改名归档（日期-金额）**  
   默认**不勾选**；勾选后会严格**保留原发票不动**，在 `查验输出\已归档_日期-金额\` 下按原相对路径成对复制改名：
   - 原发票副本：`YYYYMMDD-金额(2位小数)<原后缀>`（示例：`20261220-128.50.pdf`）
   - 查验结果副本：`YYYYMMDD-金额(2位小数)_查验<结果后缀>`（示例：`20261220-128.50_查验.pdf`）
   - 同目录重名自动成对追加 `_2`、`_3`；缺开票日期或金额时保留原名并追加 `_待核对`，同时写入运行日志与台账备注。

---

## 输出目录结构 Output Layout

顶层 `查验输出\` 仅保留 `state.json`、`查验汇总台账.xlsx` 与结果子目录，保持整洁不混杂：

```text
# 情况 A：未勾选「一键改名归档」
查验输出/
├── state.json                         # 断点续跑状态记录
├── 查验汇总台账.xlsx                   # 总台账（明细 + 按文件夹汇总）
└── 查验结果PDF/
    └── <原相对文件夹>/
        └── xxx_查验结果.pdf

# 情况 B：勾选「一键改名归档」（外层不再保留 *_查验结果.pdf）
查验输出/
├── state.json
├── 查验汇总台账.xlsx
└── 已归档_日期-金额/
    └── <原相对文件夹>/
        ├── 20261220-128.50.pdf
        └── 20261220-128.50_查验.pdf
```

`查验汇总台账.xlsx` 包含两张工作表：
- **发票查验汇总**：来源文件夹、填入方式（`导入` / `填写`）、耗时（秒）、归档新文件名、状态与备注等完整明细；
- **按文件夹汇总**：自动统计每个子文件夹的总张数、成功/失败/跳过数与总金额。

---

## 进阶配置 Advanced

<details>
<summary><b>可选：视觉大模型 API 备用引擎（点击展开）</b></summary>

<br>

如需针对极少数复杂彩色汉字或强干扰验证码提升自动识别率：

1. 点击主界面 **设置与连接测试**。
2. 将识别模式切换为 **视觉大模型 API**（默认仍为 `ONNX小模型识别，默认`）。
3. 提供两个配置页签：
   - **DeepSeek Flash（预设）**：已预填 `https://api.deepseek.com` 与模型 `deepseek-flash`，只需填入自己的 API Key；
   - **自定义 API**：支持 OpenAI 兼容 / Gemini / Anthropic 协议，自定义 Base URL、模型名与 API Key。
4. 点击 **测试连接** 验证连通性。程序不内置任何密钥，启用时仅发送单张验证码局部图与颜色提示文案，不上传任何发票业务数据。

</details>

<details>
<summary><b>首次实机选择器校准指南（selectors.yaml）（点击展开）</b></summary>

<br>

若国税局查验平台（`https://inv-veri.chinatax.gov.cn/fpcygzfw/national-invoice-check`）前端改版导致日志提示 `未找到 XXX 输入框/按钮`，无需改动代码，按以下 3 步校准：

1. 浏览器打开上述查验平台，按 `F12` 打开开发者工具。
2. 用左上角元素选取箭头依次点击：**发票号码输入框、开票日期输入框、金额/校验码输入框、验证码图片、验证码输入框、查验按钮**。
3. 右键高亮 HTML 元素 -> **Copy -> Copy selector**，在软件中点击 **设置与连接测试 -> 打开 selectors.yaml**，粘贴到对应条目的第一行并保存即可。

</details>

---

## 常见问题 FAQ

<details>
<summary><b>1. 启动提示缺少 DLL 或无法加载本地识别引擎？</b></summary>

请确保将 `InvoiceVerifier-win64.zip` **完整解压**后再双击目录内的 `InvoiceVerifier.exe`，切勿仅把 `.exe` 单独拖到桌面或删减 `_internal` 目录。

</details>

<details>
<summary><b>2. Windows Defender 或杀毒软件提示风险/误报？</b></summary>

PyInstaller 打包的桌面程序偶有启发式误报。请确认压缩包下载自本仓库 [Releases](https://github.com/q43353646/InvoiceVerifier/releases/latest) 后添加信任即可。

</details>

<details>
<summary><b>3. 可以最小化浏览器在后台跑吗？</b></summary>

可以。在 **设置与连接测试 -> 浏览器运行方式** 中切换为「最小化至任务栏运行」即可，但速度会从前台约 **4 秒/张** 降至约 **17 秒/张**。

</details>

<details>
<summary><b>4. 路径或文件名包含中文能正常识别吗？</b></summary>

可以。程序已针对 Windows 中文路径做了图片读写与内存模型加载兼容处理。

</details>

<details>
<summary><b>5. Windows 深色模式下表格文字看不清怎么办？</b></summary>

最新版已内置全局浅色 Fluent 调色板锁定，直接升级到 [Releases 最新版本](https://github.com/q43353646/InvoiceVerifier/releases/latest) 即可彻底解决。

</details>

---

## 声明 Announcement

- **合规声明**：本工具仅用于辅助调用国家税务总局官方查验平台进行批量核验，**OCR 识别结果不构成发票真伪结论**，一切验真结果以官方返回页面为准。请合理控制查验频率，妥善保管个人发票文件与 API Key，切勿将含个人密钥的 `config.yaml` 上传至公开仓库。
