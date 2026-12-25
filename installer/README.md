# img2roller 安装器

把 img2roller（含内置 Python 运行环境，**不含 Blender**）打包成一个 Windows 安装程序
`img2roller-Setup-<版本>.exe`：双击打开中文图形向导，把运行环境释放到用户选择的目录。

## 构建（两条命令）

在项目根目录执行：

```
python installer/build_runtime.py          # 1) 生成 installer/out/runtime/（内置运行环境）
python installer/build.py                  # 2) 打包并拼装出 dist/img2roller-Setup-<版本>.exe
```

`build.py` 的参数：

| 参数 | 默认 | 说明 |
|---|---|---|
| `--version X.Y.Z` | `img2roller.__version__` | 安装包版本号 |
| `--runtime DIR` | `installer/out/runtime` | 要打包的运行环境目录 |
| `--out DIR` | `dist` | 输出目录 |
| `--skip-compile` | 关 | 复用 `installer/out/bin/Installer.exe`，跳过 csc 编译 |

依赖：系统自带的 .NET Framework 4 编译器
`C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe`（C# 5），
以及项目根目录的 `res/img2roller.ico`（缺失时安装器不带图标，仅打印警告）。
不做代码签名（用户已确认）。

产物：`dist/img2roller-Setup-<版本>.exe`；中间产物在 `installer/out/`
（`payload.zip`、`bin/Installer.exe`、`AssemblyInfo.cs`、`Installer.cs` 的 BOM 副本），均不进仓库。

## 校验安装包

```
python installer/verify_setup.py dist/img2roller-Setup-<版本>.exe
```

会读取尾部标记、把负载当 zip 打开，断言 python/pythonw、numpy/cv2/PIL、img2roller
源码（含 blender_job.py）与启动器齐全，并按口径确认没有捆绑 Blender 本体：
顶层条目名不得含 blender 字样，任何位置不得有 blender*.exe / blender-launcher*.exe；
img2roller 自身的 blender_job.py（驱动用户自装 Blender 的任务脚本）必须在包内。

## 静默安装测试

```
dist\img2roller-Setup-<版本>.exe --silent "D:\path\to\空目录" --log "%TEMP%\img2roller-test.log" --no-launch
```

退出码：`0` 成功、`1` 安装失败、`2` 参数错误。`--no-start-menu` 跳过开始菜单快捷方式，
`--desktop` 加建桌面快捷方式；静默模式默认不启动图形界面（`--no-launch` 显式声明同效）。
图形向导也支持 `--dir <目录>` 在启动时预填安装目录（供自动化与调试使用）。

## 安装器做了哪些事

* 把负载释放到 `<安装目录>\.staging-<GUID>`，成功后把旧的 `python\`、`app\` 移到
  `.old-<GUID>` 再替换，最后删除；**用户数据 `out\` 目录绝不删除**。
  升级安装会替换 `python\`、`app\` 和根目录下的启动器，保留 `out\`；
  安装中途失败会把旧版本挪回原位（回滚），安装目录不会出现"既无旧版也无新版"的状态；
  被中断安装遗留的 `.staging-*` / `.old-*` 临时目录会在下次安装时自动清理。
* 目录校验（放行规则）：目录为空、或含 `.img2roller-runtime` 标记（即 img2roller 的安装目录）、
  或只剩安装器自有内容（`out\`、`.staging-*`、`.old-*`）时放行；出现任何外来文件则拒绝。
* 换入分两步走，任何一步失败都会回滚：第一步把旧 `python\`、`app\` 挪去 `.old-<GUID>`、
  第二步把新树挪到位——第一步（如文件被杀毒软件扫描或编辑器占用）或第二步（新文件被占用）
  失败，都会把已挪走的旧目录原样挪回，安装目录不会出现"既无旧版也无新版"的状态。
* **安装前运行检查**：改动任何文件之前，安装器（向导与静默模式）会检查是否有 python.exe /
  pythonw.exe 正从目标目录的 `python\` 运行（按进程可执行文件路径前缀判断，机器上其他
  Python 不受影响）。有 → 向导弹框提示「img2roller 正在运行…」并停留在当前页；静默模式写
  日志并以退出码 1 结束，安装目录保持原样。检查本身失败不会拦安装。
* 开始菜单 `%APPDATA%\Microsoft\Windows\Start Menu\Programs\img2roller\` 下创建：
  「img2roller 图形界面.lnk」「img2roller 拖拽生成（把图片拖到这里）.lnk」「卸载 img2roller.lnk」；
  桌面快捷方式可选。`uninstall-list.txt` 记录全部快捷方式**以及安装器落到安装根的每个文件**
  （启动器、图标、runtime-manifest.json、`.img2roller-runtime` 标记、第三方组件与许可.txt；
  不含清单自身与运行中的卸载脚本），每次安装重写。
* 卸载脚本运行前先检查 img2roller 是否仍在运行（同样按路径前缀判断；检查失败照常继续）——
  运行中则提示并退出码 1，注册表、开始菜单、文件全部原样保留，可关闭程序后重试。
* 卸载顺序：先删运行环境（`python\`、`app\`、`.staging-*`/`.old-*` 与清单文件）→ 确认
  `python\`/`app\` 确实已删（仍被占用则提示退出码 1，保留注册表与开始菜单的卸载入口）→
  再删开始菜单、快捷方式与注册表项 → 最后删清单并自删。
* 清单删除用 PowerShell 按 UTF-8 逐个精确删除（cmd 代码页会损坏非 ASCII 路径，实测验证），
  另有纯 ASCII 文件名的 for /f + del 兜底循环（无通配删除，用户自己放的 *.txt/*.cmd/*.vbs
  不受影响）。路径经 IMG2ROLLER_* 环境变量传入 PowerShell，含空格/引号的安装目录也安全。
  `out\` 保留的逻辑不变。
* 写注册表卸载项（仅 HKCU，无需管理员权限）：
  `HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\img2roller`
  （DisplayName / DisplayVersion / Publisher / InstallLocation / DisplayIcon / UninstallString /
  EstimatedSize / NoModify / NoRepair / InstallDate）。
* 日志：`%TEMP%\img2roller-setup-<yyyyMMdd-HHmmss>.log`（可用 `--log` 覆盖）。

## 设计取舍

* **内置 Python**：安装包自带可运行的 embeddable Python + 依赖（numpy/cv2/PIL），开箱即用。
* **不含 Blender**：生成 STL 必须另装 Blender（免费，https://www.blender.org/download/）；
  安装向导在欢迎页和完成页都做了醒目提示，只看预览不需要 Blender。
* **只写 HKCU**：全部按「当前用户安装」设计，不需要 UAC 提权；卸载项也在 HKCU 下。
* **尾部附加负载**：`[PE][payload.zip][16 字节尾部]`，尾部是 8 字节小端偏移 +
  8 字节魔数 `IMG2ROL1`；定位魔数时从文件尾向前最多回扫 1 MB，因此事后附加
  Authenticode 签名不会破坏负载定位。
* **未做代码签名**（用户已确认本次不签名）。
* 安装器本体为 C# 5 / WinForms（.NET Framework 4 自带 csc 编译），无第三方依赖。

## 许可证

img2roller 采用 MIT 许可证（见项目根 `LICENSE`）。安装器源码（`installer/Installer.cs`、
`installer/build.py`、`installer/verify_setup.py`）随项目同以 MIT 发布；内置 Python
及第三方库（numpy/OpenCV/Pillow 等）的许可文本随运行环境中的
`第三方组件与许可.txt` 分发。
