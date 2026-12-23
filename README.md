# PvZ ESP Overlay

面向**本地单机版《植物大战僵尸》（Plants vs. Zombies）**的轻量级外部方框与顶部射线叠加层工具，适合作为 Windows 外部 Overlay 渲染、高 DPI 客户区对齐及只读内存结构体解析的学习/调试示例。

> **免责声明**：本项目仅限本地单机版《植物大战僵尸》个人学习、逆向调试与娱乐用途，不修改游戏二进制文件、不注入 DLL、不写入游戏内存，不适用于任何联机游戏。

---

## 核心特性

- **纯外部只读叠加层**：通过独立透明、点击穿透、不抢焦点的原生 Win32 分层窗口（`WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE`）+ 双缓冲 GDI 零闪烁渲染，零侵入游戏进程。
- **精准包裹与腾空修正**：从 `DataArray<Zombie>` 单次整块读取僵尸列表，自动过滤空槽位（`mID`）、已死亡/濒死动画、`NaN`/`(0,0)` 与离屏单位；支持受击框外扩边距（`box_padding`）与腾空高度（`mAltitude`）修正。
- **顶部锚点发散射线**：在游戏画面顶部中心绘制锚点，并向每个存活僵尸方框顶边中点发散红色连线（可在小界面一键开关）。
- **无控制台轻量开关界面**：双击运行不弹黑色命令行窗口，默认隐藏调试日志；提供简洁的暗色开关面板（总开关、红框开关、射线开关、仅前台显示、调试日志开关、游戏版本切换、快捷打开配置/日志）。
- **高 DPI 对齐与配置热重载**：启用 `Per-Monitor V2` DPI 感知，客户区移动/缩放/最小化自动同步；编辑 `offsets.json` 保存后 1 秒内自动热重载。

---

## 快速开始

### 方式一：直接运行 Release 可执行文件
1. 将《植物大战僵尸》切换为**窗口模式**（取消勾选“全屏”，外部叠加层无法覆盖 DirectX 独占全屏）。
2. 从 GitHub Releases 下载并运行 `PvZ-ESP-Overlay.exe`（首次运行若同目录无 `offsets.json` 会自动生成）。
3. 在弹出的小界面中选择对应版本档位（如 Steam 年度版 `pvz_goty_1_2_0_1096` 或原版 `pvz_1_0_0_1051`），自由开关红框、顶部射线或调试日志。

> **关于 Windows SmartScreen / 安全提示的说明**：
> 由于本项目是免费开源工具、未使用付费商业代码签名证书（Authenticode CA），首次运行未签名的 `.exe` 时 Windows 可能会弹出“Windows 已保护你的电脑（未知发布者）”提示，这属于 Windows 的正常保护机制。你可以点击 **更多信息 → 仍要运行**，或者直接阅读源码后按下方步骤自行从源码运行/本地打包。

### 方式二：从源码运行（推荐开发者）
```powershell
pip install -r requirements.txt
python main.py

# 如需终端控制台实时输出日志进行偏移调试：
python main.py --cli
```

### 自行打包 EXE
```powershell
# 单文件无控制台 EXE（输出到 dist\PvZ-ESP-Overlay.exe）
.\build_exe.ps1 -Mode onefile

# 目录版无控制台 EXE（推荐压缩为 ZIP 上传 GitHub Releases，误报率远低于单文件自解压壳）
.\build_exe.ps1 -Mode onedir
```

---

## 项目结构

```text
pvz-esp-overlay/
├── main.py             # 程序入口：DPI 感知初始化、默认配置释放、GUI/CLI 启动路由
├── ui.py               # 轻量暗色开关小界面（tkinter + ttk）
├── engine.py           # 后台工作线程：60 FPS 同步循环、热重载、状态推送
├── overlay.py          # 原生 Win32 透明/点击穿透/双缓冲 GDI 叠加层（红框 + 顶部射线）
├── memory_reader.py    # pymem 只读批量读取 DataArray<Zombie> 与多层槽位过滤
├── window_tracker.py   # Per-Monitor V2 DPI 感知、进程/标题匹配窗口与客户区追踪
├── config.py           # 配置文件与十六进制偏移解析
├── logger.py           # 默认隐藏、按需开启的 UTF-8 滚动日志
├── offsets.json        # 多版本偏移预设与渲染样式配置
├── build_exe.ps1       # PyInstaller 打包脚本（嵌入图标、PE 版本信息与 Manifest）
├── version_info.txt    # Windows PE 文件版本元数据
├── app.manifest        # asInvoker 与 PerMonitorV2 清单
├── app.ico             # 应用图标
└── requirements.txt    # 依赖列表（pymem, pywin32）
```

---

## 内置版本偏移与 Cheat Engine 自查指南

已在 [offsets.json](offsets.json) 内置以下 3 套常见 PC 版本预设：

| 配置档 | 适用版本 | 进程名 | 基址 → Board → 僵尸数组 | 步长 |
| --- | --- | --- | --- | --- |
| `pvz_goty_1_2_0_1096` | 年度版 GOTY 1.2.0.1096（Steam 常见） | `popcapgame1.exe` | `0x731C50` → `+0x868` → `+0xA8` | `0x168` |
| `pvz_goty_1_2_0_1073` | 年度版 GOTY 1.2.0.1073 | `popcapgame1.exe` | `0x729670` → `+0x868` → `+0xA8` | `0x168` |
| `pvz_1_0_0_1051` | 原版 / 经典汉化原版 1.0.0.1051 | `PlantsVsZombies.exe` | `0x6A9EC0` → `+0x768` → `+0x90` | `0x15C` |

如果你的本地改版/发行版偏移不同，可勾选界面中的 **写入调试日志** 查看 `pvz-esp-overlay.log` 指针链诊断，并按以下步骤用 Cheat Engine（CE）核对：

1. CE 附加到游戏主进程（`PlantsVsZombies.exe` 或 `popcapgame1.exe`）。
2. 进入关卡出现僵尸后，扫描 **Float `500`～`850`**，前进几帧扫描 **减少的值**，锁定单只僵尸的 `X` 地址 `Z_X`（`Z_X + 0x04` 为 `Y`）。
3. 僵尸对象基址通常为 `Z_Base = Z_X - 0x2C`；找第 2 只僵尸的 `Z2_X`，差值 `Z2_X - Z_X` 即为 `zombie_stride`；末尾 4 字节（`stride - 4`）为 `DataArray` 的 `mID`，`+0xEC`（Byte）为死亡标志。
4. 对 `Z_Base` 做深度为 3 的指针扫描，即可定位 `[[基址] + board_offset] + zombie_array_offset`，填入 `offsets.json` 保存即可热生效。

---

## License

[MIT](LICENSE)
