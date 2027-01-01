# img2roller —— 图片一键转 3D 打印滚章滚筒

给一张图片，自动生成一个能把它「印」出来的 3D 打印滚筒印章（STL），输出目录里同时附上配套的两个滚筒把和销钉 STL。滚筒把不是固定的参考件：它按本次滚筒的半径和长度生成，两半压合固定。建模由 Blender 在后台完成，你不需要打开 Blender，只需要一张图。v0.2.0 起提供图形界面和 Windows 安装包（内置 Python 运行环境，不需要另装 Python；Blender 需要另装）。

## 效果一览

下面用的是项目自带的示例图 `examples/geometric_shapes.png`（纯几何图形，由代码生成，不含第三方素材）：

| 输入图片 | 生成的滚筒（整体） |
|:---:|:---:|
| <img src="examples/geometric_shapes.png" width="380" alt="输入图片"> | <img src="docs/roller_overview.png" width="320" alt="滚筒整体预览"> |
| 图案特写（凸起部分按油墨色显示） | 印在纸上一圈的效果 |
| <img src="docs/roller_closeup.png" width="320" alt="滚筒图案特写"> | <img src="docs/print_preview.png" width="380" alt="印出的效果"> |

装配在一起的样子：滚筒 + 按尺寸生成的两个滚筒把 + 两根销钉（蓝 = 带槽，黄 = 带榫）：

<img src="docs/handles_assembled.png" width="520" alt="滚筒与两个握把、销钉的装配预览">

## 三步上手（安装包，推荐）

1. 安装 [Blender](https://www.blender.org/download/)（免费）。生成 STL 时 img2roller 会在后台调用它；只在窗口里看预览可以不装（本项目在 Blender 5.3.1 上开发和测试，其他版本未测试）。
2. 到 GitHub 仓库的 [Releases](https://github.com/ShzHanson/img2roller/releases) 页下载 `img2roller-Setup-x.y.z.exe`，双击安装。安装包内置 Python 运行环境，不需要另装 Python，也不需要管理员权限；默认装到 `%LOCALAPPDATA%\Programs\img2roller`，可以改。安装向导首页和完成页都会提醒「需要另装 Blender」。安装包没有做数字签名，首次运行如果出现「Windows 已保护你的电脑」，点「更多信息 → 仍要运行」。
3. 开始菜单 → img2roller → 「img2roller 图形界面」，在窗口里选图、调参数生成；或把图片拖到「img2roller 拖拽生成（把图片拖到这里）」上直接生成，结果在安装目录的 `out\<图片名>\` 里。把里面的 STL 拿去切片打印即可。

卸载：开始菜单 → img2roller → 「卸载 img2roller」，或 Windows 设置 → 应用。卸载会保留安装目录 `out\` 里的生成结果。

## 从源码运行（开发者）

1. 安装 **Python 3.11+** 和 **Blender**（本项目在 Blender 5.3.1 上开发和测试，其他版本未测试）。
2. 双击 `setup_env.bat`，等待它装好依赖（需联网）。
3. 两种用法任选（详见下面的「用法」）：双击 `图形界面.bat`，在窗口里选图、调参数再生成；或把一张或多张图片（PNG / JPG / WebP 等）拖到 `生成滚轮.bat` 上直接生成。拖拽的结果在项目目录的 `out\<图片名>\` 里，图形界面默认输出到图片旁的 `<图片名>_roller\`（可自行更改），把里面的 STL 拿去切片打印即可。

## 它是怎么工作的

- **图章是镜像的**：滚筒表面的图案是左右翻转的，滚到纸上才是一幅正的图。渲染预览里看到的就是实际滚筒表面（已翻转）。
- **图案绕滚筒一整圈**：图片被卷贴到圆柱面上；`--repeat` 可以让同一张图绕圈重复印几份。
- **要上墨的部分是 0.42 mm 高的凸起**：相当于传统印章的凸起印面，上墨后只有凸起部分接触纸面。凸起有两种生成方式（`--relief-mode`）：默认 `raster` 按掩膜逐段直接生成凸起网格，对任何图片都稳健；`vector` 先把掩膜描迹成轮廓多边形再填充挤出，边缘更圆滑、文件更小，但它是**实验性**功能：复杂图案常因轮廓自相接触而建不出（部件被跳过并警告），日常请用默认 `raster`，`vector` 仅用于测试简单图形。
- **滚一圈印出一条**：滚筒滚过一圈，在纸上留下一圈图案（默认一圈约 156.5 mm，轴向可印带宽 62 mm）。图比一圈窄时两侧留白。
- **单色印刷**：单色滚章一次只能印一种颜色，所以彩色图要先变成黑白二值。四种上墨方式（`--mode`）：
  - `dark`（默认）：按亮度阈值，深色部分上墨。适合大多数图；彩色图会印成单色，浅色部分（如肤色、白色）留白。
  - `not-bg`：与背景色不同的部分都上墨。背景干净、想把浅色元素也印出来时用；`--bg-color` 可指定背景色。
  - `color`：只把指定颜色上墨（`--ink-color`，可多个），适合分色印刷或只取某一种颜色。
  - `outline`：只印轮廓线（线稿风格，类似本项目提供的参考滚筒）。
- **分辨率够用就好**：印刷需要的信息量有限，分辨率过高的图片会被自动缩小（内部画布最多 400 万像素，约 0.05 mm 一个像素，远细于 0.4 mm 的喷嘴能印出的细节），既不影响印刷效果，又避免内存占用和 STL 体积失控。超过 5000 万像素的图片会被拒绝并提示先缩小。
- **重复生成不会留尾巴**：往同一个输出目录再次生成时，会先清掉上一次本工具生成的文件，不会出现新旧结果混在一起的情况。

## 从源码安装的细节

1. 安装 [Python](https://www.python.org/downloads/) 3.11 或更新版本（安装时勾选 "Add python.exe to PATH"）。
2. 安装 [Blender](https://www.blender.org/download/)（本项目在 5.3.1 上开发和测试，其他版本未测试）。装在默认位置即可，程序会自动找到；如果找不到，可以用命令行参数 `--blender` 或环境变量 `IMG2ROLLER_BLENDER` 指定 blender.exe 的完整路径。
3. 双击 `setup_env.bat`。它会自动完成：
   - 在项目目录创建 `.venv` 虚拟环境（已存在就直接复用，可以重复运行）；
   - 安装 numpy / OpenCV / Pillow 以及本项目（开发模式）；
   - 检查虚拟环境里的 Python 是否在 3.11 以上；
   - 检查能否自动找到 Blender——找不到只是提醒，不算失败；
   - 顺带检查 Python 是否带 tkinter（图形窗口需要）——没有也只是提醒，不算失败。

   `setup_env.bat` 默认通过清华大学的 PyPI 镜像（`pypi.tuna.tsinghua.edu.cn`）安装依赖，国内速度快。海外用户或想用官方源，先设置环境变量 `PIP_INDEX_URL`（例如 `https://pypi.org/simple`）再运行。

## 用法

### A. 图形界面（推荐）

安装包用户：开始菜单 → img2roller → 「img2roller 图形界面」（把图片拖到「img2roller 拖拽生成（把图片拖到这里）」上则直接生成）。源码运行：双击项目目录里的 `图形界面.bat`，稍等片刻会弹出一个约 1200×860 的窗口（可放大，最小 960×680）。把一张图片直接拖到 `图形界面.bat` 上（或用命令行 `.venv\Scripts\pythonw.exe -m img2roller.gui 图片路径` 启动，不带控制台黑窗口），窗口会直接带着这张图打开；不带图片路径时，启动后在窗口里「选择图片…」即可。

<img src="docs/gui_window.png" width="720" alt="图形界面">

窗口分四块：

- **顶栏（三行）**：图片行（「选择图片…」，右侧显示图片的像素尺寸）、输出目录行，第三行是一整行小字，同时显示「输出目录留空 = …」和 Blender 状态（「Blender：已找到」或「Blender：未找到（只能预览，无法生成 STL）」）。输出目录留空 = 图片旁的 `<图片名>_roller`，与命令行默认一致。
- **左侧参数**（可滚动，鼠标停在表单任意位置都能用滚轮滚动），从上到下四组——「滚筒」放在最上面，是为了不滚动就能看到半径 / 长度两个滑块：
  - **滚筒**：半径、长度两个滑块，旁边可直接输入精确值。滑块范围半径 10–100 mm、长度 20–200 mm，手输可以更大（命令行上限 2000 mm）；半径必须大于 9 mm、长度必须大于 16 mm，否则运行时报「滚筒尺寸不合法」。还有凸起高、「握把配合 mm」（两半握把压合的松紧，留空 = 0.25，太紧调小、太松调大）、复选框「不生成配套握把」（只要滚筒时勾上）和「放不下时自动加大滚筒」。这一组常驻一条提示：与参考滚筒（半径 24.485 mm、长 78 mm）不同时，两端环槽尺寸随半径平移，配套的两个滚筒把按本次尺寸自动生成。
  - **印出尺寸**：适配 / 固定宽度 / 固定高度三选一，加绕圈份数（1–1000）和轴向边距。
  - **上墨方式**：`dark` / `not-bg` / `color` / `outline` 四选一（下拉框），按所选方式启用阈值、背景色、上墨颜色输入；另有颜色容差、阈值前模糊、反相。
  - **清理与运行**：加粗 / 变细 / 最细线宽 / 碎点面积，姿态（upright / flat），是否保存 .blend、是否渲染预览图，blender.exe 路径和油墨颜色。
- **右侧标签页**：「印在纸上」是纸面效果预览，看它的标签标题就知道预览状态——带 `*` 表示正在按新参数重算；带 `⚠` 表示当前参数无法预览（右侧有红字提示，画面仍是上一次成功的结果，状态栏给出命令行的中文报错，比如「图片太宽」）。「滚筒尺寸」是按比例的侧视图，滚筒上方画着配套握把的轮廓（黄 = 带榫的滚筒把 1，蓝 = 带槽的滚筒把 2），拖半径 / 长度滑块时轮廓会跟着变，勾选「不生成配套握把」后只画滚筒；页内三行说明文字：第一行「半径 · 长 · 直径（含凸起）」，第二行「可印带 / 图案高」，底部「总长 · 轴孔」。生成成功后还会多出「渲染 1/2/3」三个滚筒渲染角度、「装配预览」（滚筒 + 两个握把 + 销钉装在一起；不渲染或勾了「不生成配套握把」时没有这一页）和「报告」（report.txt 内容）。标签页下方的读数依次是印出尺寸、滚筒参数（一圈周长、可印带）、表面画布与预计三角面数，以及警告。
- **底部**：「生成 STL（调用 Blender）」按钮、状态栏和日志；进度条只在生成期间出现。

预览是实时的：改任何参数都会自动重算右侧预览。它不调用 Blender（等价于命令行加 `--mask-only`，在临时目录里算完即删），所以拖滑块时约 0.5–1 秒就能刷新。点「生成 STL（调用 Blender）」才真正调用 Blender 建模，可能需要一两分钟，期间整个表单变灰、按钮禁用，完成后自动跳到渲染页（没有渲染图时跳到「报告」）。窗口用的就是同一条命令行（`img2roller.cli.main`），所以结果与命令行完全相同；往同一个输出目录再次生成，也会像命令行一样先清掉上一次的结果。

安装包版本的安装目录（默认 `%LOCALAPPDATA%\Programs\img2roller`）布局：`python\`（内置 Python 运行环境）、`app\`（程序源码、assets、示例图、docs、README）、`图形界面.vbs`（免控制台启动窗口，也可把图片拖到它上面）、`生成滚轮.cmd`（拖拽直接生成，结果在 `out\<图片名>\`）、`img2roller.cmd`（命令行入口，参数和源码版本完全一样）、`卸载 img2roller.cmd`。

### B. 拖拽

把**一张或多张**图片拖到 `生成滚轮.bat` 图标上。每张图片会在项目的 `out\<图片名>\` 里生成一套完整输出，窗口里能看到每个文件成功还是失败，结束后按任意键关闭。

### C. 命令行

在项目目录打开命令行窗口运行（建议先执行 `chcp 65001`，避免中文路径乱码）：

```
.venv\Scripts\python.exe -m img2roller 图片路径 [选项]
```

常用示例：

```bat
:: 默认：深色部分上墨，自动适配滚筒，输出全部文件
.venv\Scripts\python.exe -m img2roller 我的图.png

:: 只印轮廓线：线稿风格，细线自动按 0.35 mm 清理
.venv\Scripts\python.exe -m img2roller 我的图.png --mode outline

:: 只印红色（#c8102e）的部分：分色印刷的第一色
.venv\Scripts\python.exe -m img2roller 我的图.png --mode color --ink-color "#c8102e"

:: 把单份图的印出宽度固定为 80 mm（默认适配对这张示例图是约 120 mm）
.venv\Scripts\python.exe -m img2roller 我的图.png --width-mm 80

:: 同一张图绕滚筒重复印 2 份（比如做对称花边）
.venv\Scripts\python.exe -m img2roller 我的图.png --repeat 2

:: 想印 130 mm 宽：示例图按比例高约 65 mm，超过默认滚筒 62 mm 的印带，让滚筒自动加长（两端形状不变）
.venv\Scripts\python.exe -m img2roller examples\geometric_shapes.png --width-mm 130 --auto-body

:: 实验性：vector 方式仅供测试简单图形，复杂图案常因轮廓自相接触而建不出（日常请用默认 raster）
.venv\Scripts\python.exe -m img2roller 我的图.png --relief-mode vector

:: 只生成掩膜和预览，不调用 Blender：调阈值参数时先看效果，速度快
.venv\Scripts\python.exe -m img2roller 我的图.png --mask-only
```

退出码：`0` 成功；`2` 参数错误或尺寸放不下；`3` 找不到 Blender；`4` 建模失败。

### 选项表

| 参数 | 含义 |
|---|---|
| `INPUT` | 图片路径（PNG/JPG/WebP 等） |
| `-o/--out DIR` | 输出目录，默认 `<图片所在目录>/<图片名>_roller/` |
| `--mode {dark,not-bg,color,outline}` | 上墨方式，默认 `dark` |
| `--threshold F` | 仅 dark：固定阈值，大于 0、小于 255（默认 Otsu 自动） |
| `--bg-color HEX` | 仅 not-bg：背景色，默认自动取主色 |
| `--ink-color HEX [HEX ...]` | 仅 color：要上墨的颜色 |
| `--color-tol F` | not-bg/color 的颜色容差，0–255，默认 60 |
| `--invert`、`--blur F` | 掩膜反相、阈值前高斯模糊（`F` 为 0–100） |
| `--dilate-mm F`、`--erode-mm F`、`--min-line-mm F`、`--min-island-mm2 F` | 掩膜清理，默认全 0；outline 模式下 `--min-line-mm` 未指定时自动 0.35 |
| `--relief-mode {raster,vector}` | 凸起生成方式，默认 `raster`：按掩膜逐段直接生成凸起网格，对任何图片都稳健（三角形数量与图片复杂度成正比，复杂图片约几十 MB 的 STL）；`vector` 为**实验性**：先把掩膜描迹成轮廓多边形再填充挤出，边缘更圆滑、文件更小，但复杂图案常因轮廓自相接触而建不出（部件被警告并跳过），仅供测试简单图形 |
| `--gpu-backend {auto,opengl,vulkan,default}` | 预览渲染用的 Blender 显卡后端，默认 `auto`：Windows/Linux 用 `opengl`（核显上比 Vulkan 稳，实测大网格在 Vulkan 下画面空白或只画一半），macOS 用 Blender 默认；`default` 表示完全不传该参数、由 Blender 自己决定 |
| `--fit` / `--width-mm W` / `--height-mm H` | 印出尺寸，默认 `--fit`；W、H 是单份图印在纸上的尺寸 |
| `--repeat N`（默认 1，最多 1000）、`--margin-mm M`（默认 1.0） | 绕圈重复份数、轴向边距 |
| `--auto-body` | 尺寸放不下时自动加大滚筒半径/长度 |
| `--radius R`、`--length L`、`--relief H` | 改滚筒尺寸，默认 = 参考滚筒；半径和长度不超过 2000 mm，凸起高不超过 50 mm。配套的两个握把会按这个尺寸生成 |
| `--handle-fit F` | 握把对接处的防松筋高度 mm，0–0.6（默认 0.25）：太紧装不进就调小，太松就调大，0 = 只定位不夹紧 |
| `--no-handles` | 不生成配套的两个握把 |
| `--orientation {upright,flat}` | STL 姿态，默认 `upright` |
| `--no-blend`、`--no-render`、`--mask-only` | 不存 .blend / 不渲染预览图（3 张滚筒预览和 1 张装配预览） / 不调用 Blender（只出掩膜和预览） |
| `--blender PATH` | blender.exe 路径 |
| `--ink-rgb R,G,B` | 油墨颜色，默认 `29,56,110`：既是纸面预览的油墨色，也是三张滚筒预览里凸起部分的颜色 |
| `--quiet` | 少打印 |

所有数值参数都有合理范围，越界时会给出明确的中文错误并以退出码 `2` 结束。

### 输出文件表

输出目录里包含：

| 文件 | 内容 |
|---|---|
| `<图片名>_roller.stl` | 滚筒本体（要打印的主件） |
| `<图片名>_roller.blend` | Blender 工程文件（`--no-blend` 关掉） |
| `preview_roller_1.png` ～ `preview_roller_3.png` | 整体、图案特写、背面三个角度，凸起部分按油墨色显示（便于核对图案；实际打印是单色）（`--no-render` 关掉） |
| `preview_print.png` | 图案印在纸上一圈的效果 |
| `preview_assembled.png` | 装配预览图：滚筒 + 两个滚筒把 + 销钉装在一起（`--no-render` 或 `--no-handles` 时不生成） |
| `打印滚筒把1.stl`、`打印滚筒把2.stl` | 配套滚筒把，左右各一，按本次滚筒尺寸生成：滚筒把 1 带榫、滚筒把 2 带槽，两半压合固定（`--no-handles` 时不生成） |
| `销钉.stl` | 配套销钉（`assets/` 里唯一的现成 STL，原样复制）；滚筒两端各用一根，需要打印 2 件 |
| `report.txt` / `report.json` | 参数、尺寸、警告 |
| `debug/` | 中间文件：`ink_mask.png`、`surface_mask.png`、`job.json`，默认光栅方式还有 `relief_mesh.npy`（调参时对照用） |

`--mask-only` 时不调用 Blender，输出里没有 STL、.blend、滚筒渲染、握把和装配预览。

渲染失败的滚筒预览不会生成文件（输出目录里直接缺失），`report.json` 的 `blender.previews` 里记录了每一张的尝试结果，每条包含 `path`、`ok`、`resolution`、`attempts`、`reason`；`outputs.previews` 只列出真正存在的预览文件。

`report.json` 里的路径都相对于输出目录，`input` 只记文件名——把它发给别人排查问题时，不会暴露你的用户名和目录结构。

## 打印与装配建议

以下都是建议，不同打印机的参数需要自己微调：

- 默认 `upright` 姿态（立着打印）直接切片即可，**不需要支撑**；
- 层高用 0.10–0.16 mm：凸起高 0.42 mm，大约 3–4 层；层高太大图案会糊掉；
- 材质：PLA、PETG 都可以；TPU 更软，滚印时更贴纸，但打印更挑机器；
- 用印台均匀上墨，**先在废纸上试滚几圈**，确认效果再正式印；
- 两个握把按侧躺的姿态导出，直接切片即可，**不需要支撑**；榫头和榫槽的顶面是约 4–5 mm 的悬臂，打印后可能略微下垂，装不进时用砂纸轻磨榫头；
- 装配：① 两根销钉从两端插进滚筒的 Ø10 孔（锥面朝里，`销钉.stl` 打印 2 件）；② 把带榫的滚筒把 1 和带槽的滚筒把 2 从两侧对准、压紧到底；③ 拆开时直接拉开。配合理想是「稍有阻力地压到底」：太紧装不进就把握把配合（`--handle-fit`）调小，太松就调大，0 = 只定位不夹紧（榫槽每侧比榫头宽 0.05 mm，所以**每侧实际过盈 ≈ 握把配合 − 0.05**）。**过盈量 0.25 是按常见 FDM 经验取的，还没有实打验证。** 握把每次都按本次滚筒的尺寸生成（包括 `--auto-body` 加大之后的尺寸），换滚筒不用操心装不上；`--auto-body` 加长筒身时两端的形状完全不变，加大半径时轴孔仍是 Ø10，但端面、环槽、台阶的半径会随外径一起变大。

## 参考滚筒尺寸（默认值）

默认滚筒沿用参考滚筒的尺寸：

| 项目 | 数值 |
|---|---|
| 总长 | 78.000 mm |
| 基面半径（滚筒身） | 24.485 mm |
| 凸起高（上墨面） | 0.42 mm（上墨面半径 24.905 mm） |
| 一圈周长（凸起顶面处量） | 156.5 mm |
| 可印带（轴向宽度） | 62 mm |
| 轴孔 | Ø10 mm，贯穿两端 |
| 端面半径 | 20.485 mm |
| 环槽半径 | 23.344 mm（台阶 23.485 mm） |
| 端部倒角 | 45° |
| 环槽位置 | 距端面 2.859–7.0 mm，45° 斜坡延伸到 8.0 mm |

**握把如何随滚筒变**：握把不是参考件，每次生成都按本次滚筒的半径和长度重新建模——端板离滚筒端面 1 mm、横梁离油墨面 2 mm、握把块 64 × 24 mm 不变、横梁厚 6–10 mm 随半径变化、短滚筒上握把块变薄。半径或长度一变，握把就按新尺寸重新生成。

`--fit`（默认）把图在可印带内尽量放大并居中，图比一圈窄时两侧留白。给了 `--width-mm` / `--height-mm` 而放不下时，要么加 `--auto-body` 让滚筒自动变大（多数情况只是加长筒身，两端形状不变），要么改小尺寸或改用默认适配。

## 常见问题

| 现象 | 试试 |
|---|---|
| 双击 `图形界面.bat` 没有反应 / 没有窗口 | 多半是这个 Python 没带 tkinter：重新运行 `setup_env.bat`，看输出里有没有 tkinter 的 WARNING；或用 [python.org](https://www.python.org/downloads/) 官方安装包重装 Python 3.11+（tcl/tk 默认勾选），再跑一次 `setup_env.bat` |
| 窗口里提示界面出错 | 错误详情写在系统临时目录的 `img2roller_gui_error.log` 里，连同输出目录的 `report.txt` 一起反馈 |
| 安装包双击后提示「已保护你的电脑」/ 没有签名 | 安装包未做代码签名：点「更多信息 → 仍要运行」继续安装 |
| 安装包装好了，点生成时提示找不到 Blender | 先安装 Blender（[blender.org](https://www.blender.org/download/)，免费），装完重开窗口；装在非默认位置时，在窗口「清理与运行」组的「blender.exe 路径」里填 blender.exe 的完整路径 |
| 命令行怎么用（安装包版本） | 在安装目录里打开命令行运行 `img2roller.cmd 图片路径 [选项]`，参数和源码版本完全一样 |
| 细线印不出来 / 易断 | `--min-line-mm 0.4`（把细于 0.4 mm 的线条加粗到 0.4 mm，太细的线印不住；去掉小碎点的是 `--min-island-mm2`） |
| 碎点太多 | `--min-island-mm2 0.25`（去掉太小的孤岛） |
| 提示有部件没建出来 / 图案缺块 | 改用默认的 `--relief-mode raster`（`vector` 方式建不出轮廓自相接触的部件） |
| 图案太小 | `--width-mm` 放大单份尺寸；`--repeat` 多印几份；`--auto-body` 加大滚筒 |
| 提示尺寸放不下 | 加 `--auto-body` 自动加大滚筒，或改小 `--width-mm` / `--height-mm` |
| 换了滚筒尺寸，握把会跟着变吗？ | 会。每次生成都按当前的半径和长度重新建模两个握把，旧输出目录里的握把会被新的覆盖 |
| 两个握把合不上 / 太松怎么办？ | 调握把配合（`--handle-fit`，窗口里是「握把配合 mm」）：太紧调小、太松调大，详见「打印与装配建议」；仍然装不进就用砂纸轻磨榫头 |
| 提示找不到 Blender | 加 `--blender <blender.exe 路径>`，或设置环境变量 `IMG2ROLLER_BLENDER` |
| 预览图缺失或提示 could not be rendered | 多为集成显卡 + Blender 的 Vulkan 后端渲染大网格时掉设备（实测 Intel 核显 + Blender 5.3，160 万三角形在 1280x960 起就渲染出空白或半张 PNG）。工具会逐帧校验、自动降分辨率重试，仍失败就跳过该预览并给出警告，STL / .blend 不受影响。Windows 下 `--gpu-backend opengl` 已是默认，可尝试更新显卡驱动；完全不需要预览图时加 `--no-render` |
| 想要多色 | 每种颜色各做一个滚筒：用 `--mode color --ink-color` 分别取色打印，套色时逐个滚印 |
| 图案边缘太毛糙 | `--blur 1`（阈值前先做高斯模糊） |
| Mask 全空（什么都没选中） | 试 `--threshold` 给 dark 模式指定固定阈值，或加 `--invert` 反相 |
| 提示图片太大（超过 5000 万像素） | 先用图片工具缩小，长边约 2600 像素就足够印刷了 |
| 提示“图片分辨率过高，已自动缩小” | 正常现象，不需要处理：印刷精度不受影响，STL 反而更小；提示里给出了缩小后的尺寸 |
| 提示参数超出范围（退出码 2） | 按提示调整。例如 `--repeat` 最多 1000，`--blur` 为 0–100，`--color-tol` 为 0–255 |
| 提示“图案很密，三角面很多” | STL 会比较大、生成较慢；可以换分辨率较低的图片，或用 `--min-island-mm2` 去掉碎点 |

## 给开发者

```
src/img2roller/
  contracts.py   数据契约：滚筒/作业的共享数据结构（默认尺寸的来源）
  imaging.py     图片 → 掩膜 → 多边形
  relief.py      按掩膜生成凸起三角网格（光栅方式，默认方式）
  layout.py      尺寸与版面（适配、重复份数、边距）
  handles.py     握把的尺寸与零件清单（纯几何，随滚筒尺寸变）
  blender_job.py 在 Blender 内执行的建模脚本
  runner.py      查找并调用 Blender
  cli.py         命令行入口（含 --relief-mode 开关）
  gui/           图形界面（Tk 窗口，0.2.0 起新增，0.3.0 起侧视图带握把、有装配预览页；一切逻辑仍走命令行入口）
    app.py       窗口本体：左侧参数表单、右侧预览与读数
    params.py    窗口参数 → 命令行 argv（与 CLI 完全等价）
    jobs.py      后台线程执行 cli.main，读取 report.json
    schematic.py 滚筒侧视图几何（按比例标注尺寸，含握把轮廓）
    __main__.py  python -m img2roller.gui 入口
assets/          销钉 STL（握把由程序生成）
examples/        示例图 geometric_shapes.png：纯几何图形，由 tools/make_example_image.py 生成（无第三方素材）
docs/             README 里的预览图（用示例图实际生成的结果的缩小版）
tests/           测试（含调用 Blender 的端到端用例，需要本机装有 Blender；test_gui_*.py 为图形界面测试）
installer/       Windows 安装包的构建：build_runtime.py（组装内置运行环境）、Installer.cs（安装向导）、
                 build.py（编译安装器并拼装负载）、verify_setup.py（校验成品）、files/（安装版启动器）
res/             程序图标 img2roller.ico（由 installer/make_icon.py 生成）
tools/           测量与验收脚本：measure_parts.py（量参考件）、verify_roller.py（展开生成的 STL，
                 核对封闭性、有向体积、与表面画布的 IoU）、verify_handles.py（核对生成的握把 STL：
                 闭合、包围盒、销钉眼、不碰滚筒、无薄片三角形）、render_handles.py（渲染装配预览图）、
                 make_example_image.py（生成示例图）等
```

开发安装：`pip install -e ".[dev]"`；跑测试：

```
.\.venv\Scripts\python.exe -X utf8 -m pytest tests
```

构建安装包：`python installer/build_runtime.py` 然后 `python installer/build.py`，产物在 `dist/`。

## 许可证

本项目采用 [MIT 许可证](LICENSE)，可自由使用、修改和分发。
