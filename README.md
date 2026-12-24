# img2roller —— 图片一键转 3D 打印滚章滚筒

给一张图片，自动生成一个能把它「印」出来的 3D 打印滚筒印章（STL），输出目录里同时附上配套的滚筒把和销钉 STL。建模由 Blender 在后台完成，你不需要打开 Blender，只需要一张图。

## 效果一览

下面用的是项目自带的示例图 `examples/geometric_shapes.png`（纯几何图形，由代码生成，不含第三方素材）：

| 输入图片 | 生成的滚筒（整体） |
|:---:|:---:|
| <img src="examples/geometric_shapes.png" width="380" alt="输入图片"> | <img src="docs/roller_overview.png" width="320" alt="滚筒整体预览"> |
| 图案特写（凸起部分按油墨色显示） | 印在纸上一圈的效果 |
| <img src="docs/roller_closeup.png" width="320" alt="滚筒图案特写"> | <img src="docs/print_preview.png" width="380" alt="印出的效果"> |

## 三步上手

1. 安装 **Python 3.11+** 和 **Blender**（本项目在 Blender 5.3.1 上开发和测试，其他版本未测试）。
2. 双击 `setup_env.bat`，等待它装好依赖（需联网）。
3. 把一张或多张图片（PNG / JPG / WebP 等）拖到 `生成滚轮.bat` 上。结果在项目目录的 `out\<图片名>\` 里，把里面的 STL 拿去切片打印即可。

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

## 安装

1. 安装 [Python](https://www.python.org/downloads/) 3.11 或更新版本（安装时勾选 "Add python.exe to PATH"）。
2. 安装 [Blender](https://www.blender.org/download/)（本项目在 5.3.1 上开发和测试，其他版本未测试）。装在默认位置即可，程序会自动找到；如果找不到，可以用命令行参数 `--blender` 或环境变量 `IMG2ROLLER_BLENDER` 指定 blender.exe 的完整路径。
3. 双击 `setup_env.bat`。它会自动完成：
   - 在项目目录创建 `.venv` 虚拟环境（已存在就直接复用，可以重复运行）；
   - 安装 numpy / OpenCV / Pillow 以及本项目（开发模式）；
   - 检查虚拟环境里的 Python 是否在 3.11 以上；
   - 检查能否自动找到 Blender——找不到只是提醒，不算失败。

   `setup_env.bat` 默认通过清华大学的 PyPI 镜像（`pypi.tuna.tsinghua.edu.cn`）安装依赖，国内速度快。海外用户或想用官方源，先设置环境变量 `PIP_INDEX_URL`（例如 `https://pypi.org/simple`）再运行。

## 用法

### A. 拖拽（推荐）

把**一张或多张**图片拖到 `生成滚轮.bat` 图标上。每张图片会在项目的 `out\<图片名>\` 里生成一套完整输出，窗口里能看到每个文件成功还是失败，结束后按任意键关闭。

### B. 命令行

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
| `--radius R`、`--length L`、`--relief H` | 改滚筒尺寸，默认 = 参考滚筒；半径和长度不超过 2000 mm，凸起高不超过 50 mm |
| `--orientation {upright,flat}` | STL 姿态，默认 `upright` |
| `--no-blend`、`--no-render`、`--mask-only` | 不存 .blend / 不渲染 / 不调用 Blender（只出掩膜和预览） |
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
| `打印滚筒把1.stl`、`打印滚筒把2.stl` | 配套滚筒把，左右各一（从 `assets/` 原样复制） |
| `销钉.stl` | 配套销钉（原样复制）；滚筒两端各用一根，需要打印 2 件 |
| `report.txt` / `report.json` | 参数、尺寸、警告 |
| `debug/` | 中间文件：`ink_mask.png`、`surface_mask.png`、`job.json`，默认光栅方式还有 `relief_mesh.npy`（调参时对照用） |

`--mask-only` 时不调用 Blender，输出里没有 STL、.blend 和滚筒渲染。

渲染失败的滚筒预览不会生成文件（输出目录里直接缺失），`report.json` 的 `blender.previews` 里记录了每一张的尝试结果，每条包含 `path`、`ok`、`resolution`、`attempts`、`reason`；`outputs.previews` 只列出真正存在的预览文件。

`report.json` 里的路径都相对于输出目录，`input` 只记文件名——把它发给别人排查问题时，不会暴露你的用户名和目录结构。

## 打印与装配建议

以下都是建议，不同打印机的参数需要自己微调：

- 默认 `upright` 姿态（立着打印）直接切片即可，**不需要支撑**；
- 层高用 0.10–0.16 mm：凸起高 0.42 mm，大约 3–4 层；层高太大图案会糊掉；
- 材质：PLA、PETG 都可以；TPU 更软，滚印时更贴纸，但打印更挑机器；
- 用印台均匀上墨，**先在废纸上试滚几圈**，确认效果再正式印；
- 装配：滚筒把和销钉沿用参考件，装法同原设计（滚筒两端各一根销钉，`销钉.stl` 打印 2 件）。`--auto-body` 加长筒身时两端的形状完全不变；加大半径时轴孔仍是 Ø10，但端面、环槽、台阶的半径会随外径一起变大（只有 `--repeat` 或超过一圈的 `--width-mm` 才会触发加大半径，请先确认把手仍装得上）。

## 参考滚筒尺寸（默认值）

默认滚筒沿用参考滚筒（与配套把手匹配）：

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

`--fit`（默认）把图在可印带内尽量放大并居中，图比一圈窄时两侧留白。给了 `--width-mm` / `--height-mm` 而放不下时，要么加 `--auto-body` 让滚筒自动变大（多数情况只是加长筒身，两端形状不变），要么改小尺寸或改用默认适配。

## 常见问题

| 现象 | 试试 |
|---|---|
| 细线印不出来 / 易断 | `--min-line-mm 0.4`（把细于 0.4 mm 的线条加粗到 0.4 mm，太细的线印不住；去掉小碎点的是 `--min-island-mm2`） |
| 碎点太多 | `--min-island-mm2 0.25`（去掉太小的孤岛） |
| 提示有部件没建出来 / 图案缺块 | 改用默认的 `--relief-mode raster`（`vector` 方式建不出轮廓自相接触的部件） |
| 图案太小 | `--width-mm` 放大单份尺寸；`--repeat` 多印几份；`--auto-body` 加大滚筒 |
| 提示尺寸放不下 | 加 `--auto-body` 自动加大滚筒，或改小 `--width-mm` / `--height-mm` |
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
  blender_job.py 在 Blender 内执行的建模脚本
  runner.py      查找并调用 Blender
  cli.py         命令行入口（含 --relief-mode 开关）
assets/          配套滚筒把和销钉 STL
examples/        示例图 geometric_shapes.png：纯几何图形，由 tools/make_example_image.py 生成（无第三方素材）
docs/             README 里的预览图（用示例图实际生成的结果的缩小版）
tests/           测试（含调用 Blender 的端到端用例，需要本机装有 Blender）
tools/           测量与验收脚本：measure_parts.py（量参考件）、verify_roller.py（展开生成的 STL，
                 核对封闭性、有向体积、与表面画布的 IoU）、make_example_image.py（生成示例图）等
```

开发安装：`pip install -e ".[dev]"`；跑测试：

```
.\.venv\Scripts\python.exe -X utf8 -m pytest tests
```

## 许可证

本项目采用 [MIT 许可证](LICENSE)，可自由使用、修改和分发。
