<img src="docs/images/icon.png" width="88" align="left" alt="">

# OrcaNest

**OrcaSlicer 异形排版插件。** 按零件的真实轮廓排版，让带凹陷的零件互相嵌套。

[English](README.md)

![同一零件、同一热床：OrcaSlicer 填充热床 12 件，OrcaNest 24 件](docs/images/compare.png)

*69 mm 角码，250 × 250 mm 热床，间距 2 mm，搜索 40 秒。多次运行结果为 23–24 件。*

## 解决什么问题

OrcaSlicer 自带的排列把每个零件当作凸包处理。L 形、U 形、环形零件内侧的空位都会浪费。

OrcaNest 按真实轮廓排版，让带凹陷的零件互相嵌套。零件越接近实心矩形，提升越小。

## 功能

- **按真实轮廓排版**，保留凹陷和孔洞，可任意角度旋转。
- **按套混排**。设为 1 个支架配 2 个卡扣，排出的数量始终配套。
- **按真实形状避让支撑**。后台切片取得支撑轮廓，树枝伸向哪边，就只在哪边留位置。
- **少量零件自动收拢居中**。设好数量上限，零件就聚在热床中间。
- **应用前精确校验**，用原始几何复核间距和边界。
- **保留合格结果继续探索**。停止后可继续追加时长，结果始终对照本轮最初的盘面基线。
- **直接修改当前工程**。一键应用、切片，也能一键撤销整次排版。

![OrcaNest 界面：带支撑的支架和卡扣按套混排，半透明部分是支撑](docs/images/window.zh-CN.png)

## 安装

需要 **OrcaSlicer 2.6 或更新版本**，目前是 nightly 版。稳定版 2.5.x 缺少本插件使用的接口。

1. 在 OrcaSlicer 中打开 **Plugins → Install plugin**，浏览 **Orca Cloud**（推荐）。
2. 找到 [**OrcaNest**](https://cloud.orcaslicer.com/p/437a89bf0eab) 并安装。Orca 会自动下载所需的 Python 包，并请你确认权限。
3. 首次加载时，允许插件运行 `orca-slicer`。它用来在后台切片，取得支撑轮廓。选「否」会停用插件。

手动安装：从 [Releases](https://github.com/hyyz17200/OrcaNest/releases) 下载 `.whl`，选择 **Install local plugin**。

## 使用

1. 在盘上每种零件放一个，或按一套的用量摆放。
2. 点击画布，按 **空格**，输入 `OrcaNest` 后回车。
3. 核对每套用量，点「开始优化」。结果满意时可以提前停止；点「继续优化」可追加当前设置的求解时长。
4. 点「应用」或「应用并切片」。

零件带支撑时，点「开始优化」后 Orca 会停顿几秒导出工程副本，接着在后台切片，通常不到一分钟。轮廓会留到 Orca 退出，之后改数量或间距不用重切。

进度显示 **30 件（原 18 件）**，右侧是本轮时间，下面是「上次提升 5 分钟前」。成套主行只显示套数；补空位突出新增、淡化保留排版对象数。悬停查看总件数、净增和百分比。减量时原数量标橙，应用按钮不高亮、不默认响应回车，详情明确减件数量与对象。预览最多每秒刷新一次；日志只保留关键阶段、完整警告与错误，以及每轮一条耗时摘要，技术搜索过程留在调试记录。同一模态窗口内复用支撑轮廓，包括手绘支撑和可变层高；隐藏输入在新窗口中重新提取。

## 常见情况

- **应用后提示零件距离太近**：Orca 按凸包检查间距，互相嵌套的布局都会触发。真正的碰撞会在切片后报告为 G-code 路径冲突。
- **带支撑的零件只转 90° 的倍数**，因为支撑会随角度变化。长零件想斜放，先在 Orca 里转 45° 再打开 OrcaNest。
- **普通 Brim 不另外留位置**，相遇时由 Orca 合并或裁剪。需要各自独立时，勾选「高级」里的「按零件单独预留」，再点「按 Brim 预留」或手填距离。
- **请使用逐层打印**。逐件打印需要给喷头留空间，不适合密排。
- 搜索有时间限制，能找到较好的布局，不保证全局最优。
- 目前只在 Windows 上测试过。界面支持英文和简体中文。

## 工作原理

1. 把零件网格投影到热床，取得真实轮廓。带支撑的零件用工程副本后台切片，把支撑并入轮廓。
2. 按预留值向外扩展，再简化轮廓交给求解器。
3. 用 [PackingSolver](https://github.com/fontanf/packingsolver) 搜索密集布局。
4. 用原始轮廓重新计算间距，剔除不合格的零件。
5. 把位置和旋转写回工程，再读回核对。

详细用法见[使用说明](docs/guide.zh-CN.md)。

## 开发

```
python -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest -q
.venv\Scripts\python -m pip wheel . --no-deps -w dist
```

`python -m orcanest 工程.3mf` 可在命令行处理已保存的 3MF。

## 特别感谢

感谢 [**Organizer**](https://cloud.orcaslicer.com/p/5bf381fd42d4) 的作者 [bloodf](https://github.com/bloodf)。OrcaNest 0.7.0 的简洁界面和小批量居中受到了它的启发。Organizer 同样按真实轮廓排版，支持 OrcaSlicer 2.5 和逐件打印，也推荐你试试。

## 许可

[GPLv3](LICENSE)。内附 CPython 的 `python3.dll`，使用 [PSF 许可](orcanest/_dll/LICENSE-PYTHON.txt)。依赖 PackingSolver（MIT）、Shapely（BSD）和 NumPy（BSD）。
