<img src="docs/images/icon.png" width="88" align="left" alt="">

# OrcaNest

**OrcaSlicer 异形排版插件。** 按零件的真实轮廓排版，让带凹陷的零件互相嵌套。

[English](README.md)

![同一零件、同一热床：OrcaSlicer 填充热床 12 件，OrcaNest 24 件](docs/images/compare.png)

*69 mm 角码，250 × 250 mm 热床，间距 2 mm，边距 3 mm，搜索 40 秒。OrcaNest 0.10.0 跑了 8 次，每次都是 24 件。*

## 解决什么问题

OrcaSlicer 自带的排列把每个零件当作凸包处理。L 形、U 形、环形零件内侧的空位都会浪费。

OrcaNest 按真实轮廓排版，让带凹陷的零件互相嵌套。零件越接近实心矩形，提升越小。

## 功能

- **按真实轮廓排版**，保留凹陷和孔洞，可任意角度旋转。
- **按套混排**。设为 1 个支架配 2 个卡扣，排出的数量始终配套。
- **保留排列，只补空位**。手工摆好的零件都不动，只在剩下的空位里再添加。
- **按真实形状避让支撑**。后台切片取得支撑轮廓，树枝伸向哪边，就只在哪边留位置。
- **少量零件自动收拢居中**。设好数量上限，零件就聚在热床中间，剩下的时间用来加大热床边距。
- **避开打印机的限制**。自动避让擦拭塔和热床禁用区，给裙边留位置，零件只放在喷嘴能打到的地方。
- **每个布局都精确校验**，用原始几何复核间距和边界，通过了才显示。
- **保留最好的布局**。随时可以停止，之后还能接着优化。当前的摆法如果符合设置，只有排得更多，或者已排够上限而边距增加超过 0.1 mm 时，才会替换。
- **直接修改当前工程**。一键应用、切片，也能一键撤销整次排版。

![OrcaNest 界面：带支撑的支架和卡扣按套混排，半透明部分是支撑](docs/images/window.zh-CN.png)

## 安装

需要 **OrcaSlicer 2.6 或更新版本**，目前是 nightly 版。稳定版 2.5.x 缺少本插件使用的接口。

1. 在 OrcaSlicer 中打开「文件 → 插件」，点「安装插件」，会转到 Orca Cloud。
2. 找到 [**OrcaNest**](https://cloud.orcaslicer.com/p/437a89bf0eab) 并安装。Orca 会自动下载所需的 Python 包，并请你确认权限。
3. 首次加载时，允许插件运行 `orca-slicer`。它用来在后台切片，取得支撑轮廓。选「否」会停用插件。

手动安装：从 [Releases](https://github.com/hyyz17200/OrcaNest/releases) 下载 `.whl`，点「安装插件」旁的箭头，选「安装本地插件」。

## 使用

1. 在盘上每种零件放一个，或按一套的用量摆放。
2. 点击画布，按 **空格**，输入 `OrcaNest` 后回车。
3. 核对每套用量，点「开始优化」。结果满意时可以提前停止；想再多排几件，点「继续优化」追加时间。
4. 点「应用」或「应用并切片」。

零件带支撑时，点「开始优化」后 Orca 会停顿几秒导出工程副本，接着在后台切片，通常不到一分钟。支撑轮廓会留到 Orca 退出，之后改数量或间距不用重切。带手绘支撑或可变层高的零件，每次新开窗口都要重切。

搜索时，窗口会显示现在和原来的数量，如 **30 件（原 18 件）**，以及上次提升在多久以前。其他内容见[使用说明](docs/guide.zh-CN.md)。

## 常见情况

- **应用后提示零件距离太近**：Orca 按凸包检查间距，互相嵌套的布局都会触发。真正的碰撞会在切片后报告为 G-code 路径冲突。
- **带支撑的零件只转 90° 的倍数**，因为支撑会随角度变化。长零件想斜放，先在 Orca 里转 45° 再打开 OrcaNest。
- **普通 Brim 不另外留位置**，相遇时由 Orca 合并或裁剪。需要各自独立时，勾选「高级」里的「按零件单独预留」，再点「按 Brim 预留」或手填距离。
- **请使用逐层打印**。逐件打印需要给喷头留空间，不适合密排。
- 搜索有时间限制，能找到较好的布局，不保证全局最优。
- 目前只在 Windows 上测试过，双喷嘴机型只用 Orca 切片核对过。界面支持英文和简体中文。

## 工作原理

1. 把零件网格投影到热床，取得真实轮廓。带支撑的零件用工程副本后台切片，把支撑并入轮廓。
2. 按预留值向外扩展，再简化轮廓交给求解器。
3. 用 [PackingSolver](https://github.com/fontanf/packingsolver) 搜索密集布局。
4. 每次找到更好的布局，都用原始轮廓重新计算间距，剔除不合格的零件。
5. 把位置和旋转写回工程，再读回核对。

详细用法见[使用说明](docs/guide.zh-CN.md)，每一版的变化见[更新日志（英文）](CHANGELOG.md)。

## 开发

```
python -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest -q
.venv\Scripts\python -m pip wheel . --no-deps -w dist
.venv\Scripts\python tools/check_wheel.py dist/orcanest-0.12.0-py3-none-any.whl
```

`python -m orcanest 工程.3mf` 可在命令行处理已保存的 3MF。

## 特别感谢

感谢 [**Organizer**](https://cloud.orcaslicer.com/p/5bf381fd42d4) 的作者 [bloodf](https://github.com/bloodf)。OrcaNest 0.7.0 的简洁界面和小批量居中受到了它的启发。Organizer 同样按真实轮廓排版，支持 OrcaSlicer 2.5 和逐件打印，也推荐你试试。

## 许可

[GPLv3](LICENSE)。内附 CPython 的 `python3.dll`，使用 [PSF 许可](orcanest/_dll/LICENSE-PYTHON.txt)。依赖 PackingSolver（MIT）、Shapely（BSD）和 NumPy（BSD）。
