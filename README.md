# ModelBrowser 模型浏览器

本地离线的 3D 模型库 + 查看器：把 VaM CUA 导出（`.assetbundle` + 同名 `.assetbundle.p2c`）和 `.glb` 收进一个数据文件夹，后台自动转换/入库并生成缩略图，用缩略图网格浏览、查找，点开即可查看并调节光照。

- 当前进度：**M3 完成 + 0.4.15 材质智能分组/组调/手动分组（头发/皮肤/衣服/五官/其他）**（M4 收尾待做）
- 方案文档：[`开发设计文档.md`](开发设计文档.md)
- 运行：双击 `publish\ModelBrowser.exe`（单文件，需要 .NET 8 WindowsDesktop 运行时；WebView2 运行时由系统 Edge 提供；转换需要本机 Python 3）

## 使用

1. 双击 `publish\ModelBrowser.exe`。数据目录默认在 exe 旁的 `data\`（可在「设置」里改，重启生效）。
2. 把文件拖进窗口（可一次多个），或点「导入文件…」：
   - **`.glb`**：直接入库并生成缩略图。
   - **`.assetbundle`**（PersonToCUAMotion 导出）：必须是完整导出——同目录有 `<名称>.assetbundle.p2c\snapshot.p2cn`；只拖 `.assetbundle.p2c` 文件夹也可以，会自动配同名的 `.assetbundle`。后台调用 Python 转换出 GLB 再入库；原始 `.assetbundle/.p2c` 不复制进库。
3. 右下角「导入队列」实时显示阶段：`排队中 → 转换 GLB（明细行/百分比进度条） → 写入模型库 → 生成缩略图 → 导入完成`；失败显示错误原因。进行中任务可点「取消」（会立即结束 Python 进程树并清理临时文件），失败/已取消任务可点「重试」。
4. 再次拖入相同模型会弹窗询问「取消导入 / 替换已有」（保留原 id、名称和专属光照，只换模型并重生成缩略图）。
5. 卡片悬停可重命名、重新生成缩略图、删除（整个模型文件夹送 Windows 回收站）。
6. 顶栏「设置」可调：Python 路径（留空自动探测，显示当前生效路径）、头发细分密度（默认 10）、发丝采样点数（默认 48，4～96，越大越顺滑）、发丝宽度 mm（0=自动）、曲面平滑（默认开，减少低模轮廓折线）、镜像 X 轴、贴图上下翻转、无进度超时（默认 300 秒）、最长时限（默认 900 秒）、缩略图浏览器路径、数据目录。设置保存在 `%LOCALAPPDATA%\ModelBrowser\settings.json`（可用环境变量 `MODELBROWSER_SETTINGS` 覆盖路径），保存后对下一次转换/截图立即生效；数据目录修改在下次启动生效。
7. 缩略图光照与查看页同优先级（模型专属 > 全局默认 > 内置棚拍）：在查看页调好光并保存后，点缩略图上的「重新生成缩略图」即按当前生效光照重画；改全局默认不会自动重画旧缩略图。
8. 查看页材质面板：右下「保存当前状态」可把当前已勾选的材质保存为一个命名状态（仅显示已勾选材质；同名覆盖，每个模型最多 20 个）；画面正上方「材质状态」栏列出「全部」与已保存状态，点一下快速切换，状态右侧 × 可删除；**已选中的状态再点一下可就地重命名（Enter 确认 / Esc 取消，重名会提示且不修改），按住状态标签左右拖动可调整顺序（拖动时标签变为虚线淡影并跟随鼠标显示浮动虚影）**；状态、隐藏材质与面板折叠状态按模型保存在模型目录 `viewer.json`（重启程序或换浏览器都不丢；浏览器 localStorage 仅作本地缓存）。
9. 查看页右键单击模型上的材质即可隐藏该材质（自动同步右侧复选框、计数、隐藏配置与状态高亮，底部提示「已隐藏：名称」）；右键拖动仍为平移，不会误隐藏；隐藏后的材质在右侧面板重新勾选或点「全部显示」恢复。

## M3 已实现

| 项 | 状态 | 说明 |
|---|---|---|
| 转换脚本迁入 | 完成 | `scripts\p2c_to_obj.py`、`scripts\p2c_to_glb.py`（来自 P2cConverter）；`p2c_to_obj.py` 新增 `--glb-only`：只导出 GLB（跳过 OBJ / MTL / 贴图写出 / 网页查看器），保留 `OUTPUT_DIR` / `PROGRESS` 协议与原项目行为不变 |
| `.assetbundle` 导入 | 完成 | 队列任务先 `converting`（解析 `PROGRESS` 行驱动进度、`OUTPUT_DIR` 定位 GLB），再走 GLB 统计/判重/入库；`model.json.sourceType="p2c"`，名称取 `.assetbundle` 前缀 |
| 转换进程管理 | 完成 | `ConverterRunner`：独立临时目录 `data\tmp\job-<id>\`；按设置的空闲超时 / 最长时限杀进程树；取消立即杀进程树；完整日志写 `data\logs\convert-<id>.log`；任何失败/取消/完成后清理临时目录；启动时清理超过 24 小时的 `job-*`/`thumb-*` |
| 队列操作 | 完成 | `POST /api/import/jobs/<id>/cancel`（排队/重复等待直接取消并清理，转换中杀进程树）、`POST /api/import/jobs/<id>/retry`（失败/已取消重新入队） |
| 设置 API/页面 | 完成 | `GET/POST /api/settings`：数值范围与路径校验（非法返回 400 中文原因）；返回当前生效/自动探测的 Python 与浏览器路径、数据目录待重启提示；前端模态框支持「恢复默认（仅填表）/取消/保存」与行内错误 |
| 输入校验 | 完成 | `.assetbundle` 缺少 `.p2c\snapshot.p2cn` 立即失败并提示；`.p2c` 文件夹自动配对同名 `.assetbundle`，找不到则明确报错 |
| 发布 | 完成 | `publish\` 含 `ModelBrowser.exe`、`web\`、`scripts\`（`PYTHONDONTWRITEBYTECODE=1`，运行时不在 scripts 里生成 `__pycache__`） |

## 0.4.1 轮廓与头发平滑优化

| 项 | 说明 |
|---|---|
| 头发顺滑 | 旧版采样点数被引导点数封顶（默认 16 会把 28/36 点引导线降采样成折线）；现改为按设置值向上重采样（Catmull-Rom 样条），默认 48 点，可调 4～96 |
| 模型轮廓 | 源 `.assetbundle` 的低模皮肤/衣物在转换时做 1 级 Phong 细分：每个三角面一分为四，边中点沿顶点法线弯曲；网格开边界保持直线，相邻部件不裂缝；牙齿、指甲、鞋、饰品等硬表面跳过 |
| 开关 | 设置页「曲面平滑」默认开，关闭后转换传 `--no-smooth`；脚本也支持 `--smooth-levels N`（1～3，默认 1） |
| 实测（Preview_June） | 455,168 → 1,367,050 三角面（模型 203,330 + 头发 1,163,720）；GLB 35.6 → 67.4 MB；转换 23.4 → 约 25～27 秒；缩略图 720×900 正常 |
| 回退 | 设置关闭「曲面平滑」+ 发丝采样点数 16，转换为 `--no-smooth --hair-points 16`，实测输出与旧版一致：455,168 三角面 / 35,624,532 字节 |

### 缩略图耗时（0.4.2）

- 旧实现强制 SwiftShader 软件渲染并用 `--virtual-time-budget=15000` 等页面结束才截图，70 MB 模型约 9.4～10.2 秒。
- 现改为 headless Chrome + DevTools 协议：GPU 优先（失败自动回退 SwiftShader），页面置 `window.__THUMB_READY` 后立即截图，就绪后停止渲染循环；同模型实测约 **3.1～3.3 秒**。
- 单文件发布修正：`web`、`scripts` 显式 `ExcludeFromSingleFile=true`，避免 `three.min.js` 被打进 exe 而发布目录缺文件。

### 发根散布优化（0.4.3）

- 旧版同一引导发束的细分发丝全部从引导根点同一点出发，发根聚成一个粗黑钩；根处还容易露出较宽发缝。
- 现转换时按每根引导发束与最近邻发根的距离自动决定根部散布半径（`1.15 × 最近邻根距`，封顶 `min(0.75 × _MaxSpread, 11 mm)`，下限 1.5 mm），在根处沿头皮切向（法向只保留 35%）按圆盘散布各发丝根点；散布随发长快速过渡到原有发梢偏移，发梢形状与三角面数不变。
- 实测（Preview_June）：3 套头发根部散布半径中位数 9.3 / 10.6 / 7.6 mm（最大 11 mm）；发缝明显变窄，发根由单点黑钩变为多根细丝；1,367,050 三角面、约 24.5 秒，与改动前一致。
- 无需设置；已入库的旧模型重新导入并选择「替换已有」后生效。

### 材质与头皮修正（0.4.4）

转换 `Desktop\girl\Girl.assetbundle` 时发现材质映射遗漏，已修正：

| 项 | 旧表现 | 现在 |
|---|---|---|
| 头皮纹理 | `MainSeparateAlphaLayerScalp` 的 `_Color` 为 `[0,0,0,0]`，被当成基础色 → 头皮帽完全透明，头顶像秃了 | 用 `_MainTex` 彩绘发丝 × 头发粒子平均色，`_AlphaTex` 作覆盖（×2 提高覆盖，对应双 pass 累积），保留发缝 |
| 衣物/头饰/纹身反光 | `Transparent*SeparateAlpha` 分支丢弃法线、粗糙度只看 `_Shininess`、忽略 `_SpecColor/_SpecTex/_SpecInt`、`_Color` 当线性色 | 补回法线；粗糙度按 `_GlossTex/_GlossOffset + _Shininess`；染色高光走 `KHR_materials_specular`；`_Color/_SpecColor` sRGB→线性；`_DiffOffset` 调亮度；`_DiffOffset=-1` 金属件走金属工作流 |
| 透明度 | 无 `_MainTex` 时 `_AlphaTex` 只取 alpha、RGB 被当纯白；近全不透明 alpha 也走混合 | 保留 `_AlphaTex` 的 RGB 灰度细节（纹身/睫毛）；近全不透明 alpha（白领口）改 OPAQUE 避免接缝闪烁/排序；耳环等黑底金高光不再整体变金 |
| 实测（Girl） | 230,800 + 975,720 三角面，35 张贴图，57.7 MB，约 29 秒 | 三角面数不变，45 张贴图，63.0 MB，约 37 秒 |
| 回归（Preview_June） | 70.7 MB，约 28 秒 | 73.3 MB（补回 15 张法线等），约 42 秒；`m3/m2/api` 自测全过 |

- 无需设置；已入库的旧模型重新导入并选择「替换已有」后生效。

### 通用反光与透明映射（0.4.5）

按 VaM 着色器族与材质参数统一映射（不依赖材质名，适用于所有 CUA 导出）：

| 项 | 规则 |
|---|---|
| 颜色 | `_Color` 按 sRGB→线性作为基础色，`_SpecColor` 按线性高光反射率；`_DiffOffset` 缩放漫反射 |
| 透明度 | alpha = 纹理 alpha（`_AlphaTex` 优先） × `_Color.a` × `(1+_AlphaAdjust)`；无 `_MainTex` 时保留 `_AlphaTex` 的 RGB 灰度细节；alpha 均值×倍率 ≥ 0.99 时按不透明输出，避免接缝混合杂点 |
| 粗糙度 | `gloss = mean(_GlossTex 亮度) + _GlossOffset`（无贴图默认 1）；`shin = (_Shininess-2)/6`；`glossy = 0.7·gloss + 0.3·shin`；`roughness = clamp(1 - 0.9·glossy, 0.22, 0.95)` |
| 高光 | `spec_rgb = _SpecColor × SpecTex`；`spec_eff = _SpecInt × (1+_SpecOffset) × (1+2·_IBLFilter)`；写入 `KHR_materials_specular`（`specularColorFactor = clamp(spec_rgb×spec_eff, ≤16)`） |
| 金属 | `_DiffOffset ≤ -0.9`，或黑底 `_MainTex` + 强高光（无 alpha 贴图）→ 金属工作流：baseColor = `_SpecColor × SpecTex`、metallic=1 |
| 玻璃/眼睛反光 | `Glass` 且 `_Color` 透明、无主贴图 → 透明高反壳（α=0.30，高光按 `_SpecColor×_SpecInt` 换算为绝对反射率）；`AlphaMask` 且 `_Color.a<1` → 半透明镜片（角膜/透镜） |
| 头皮 | `MainSeparateAlphaLayerScalp`：`_MainTex` 彩绘 × 头发粒子平均色 + `_AlphaTex` 覆盖（×2） |

- 效果：耳坠恢复浅金色金属（`_MainTex` 黑 + `_SpecTex` 金）；眼睛 `EyeReflection-1` 玻璃壳不再被跳过、角膜改半透明、`Eyes` 反射层按 `_IBLFilter` 增强，虹膜出现柔和反光；面部纹身按 `_SpecColor` 得到粉色高光、更接近原版。
- 实测：`Girl` 48 draw / 122,663 顶点 / 231,504 + 975,720 三角面、63.0 MB、约 37 秒；`Preview_June` 1,367,754 三角面（+704，来自原先被跳过的玻璃眼球壳）、76.8 MB、约 43 秒；`m3/m2/api` 自测全过。

### 头发长度与重心插值还原（0.4.9）

- **`_Length` 语义修正**：VaM HairOpt 着色器把 `_Length`（长度1/2/3）当作 **0~1 的引导线长度比例**（`length = dot(_Length, barycentric)`，采样到 `length × 分段数`），不是米。旧版 0.4.8 误按绝对米截断（0.165 m 只截掉约 60%），看起来几乎没变短；现在按每条发丝的 `factor = dot(_Length, barycentric)` 截断到完整引导线弧长的对应比例。`Preview_June` 默认 `(1,1,1)` 不截断。例如 `buns both sides` 的 0.165 即保留 16.5% 长度，发包长度和 VaM 里「长度 0.17」一致。
- **重心插值补发束（仅短卷发）**：VaM 按头皮网格三角形把 3 根相邻引导线按随机重心权重混合生成渲染发丝，再用 `dot(_Length, bary)` 截断。当 `max(_Length) < 0.95`（如 Sarah 发包/刘海 0.1~0.7）时，在每个头皮三角形内生成 `S×density/三角形数` 条重心插值发丝，根点铺满三角形、发束在相邻卷发间平滑过渡；`_Length` 接近 1 的长直发（如 Preview_June）仍走原「单引导线 × density」飘带分支，避免把相邻长引导线混合后拖到脖子/脸前。
- **自适应散布**：重心模式只保留极小的逐丝抖动（`0.02~0.07 × 限幅后 _MaxSpread`）；旧的引导线直出分支仍保留 `_MaxSpread ≤ 0.03 m` 限幅与长度自适应收敛。
- **对称引导修复**：`_repair_uncurled_guides` 仅用于稀疏造型系统（4 ≤ 引导数 ≤ 64），把未卷曲直杆侧按镜像卷曲引导重建；密集长发不再做 3 cm 镜像配对，避免误配把发丝拖到脸前。
- 实测 `Girl`（test1 (2)）：GLB 57.2 MB、292,982 模型三角 + 917,816 头发三角、约 28 秒；发包、刘海、侧发长度与 VaM 截图一致。`Preview_June`：1,367,754 三角、73.3 MB、约 37 秒，长发/刘海恢复原样、发根不再聚束、脖子前无散乱发丝；`tests\m3_selftest.py` 全过。

### 头发异常扩散保护（0.4.7）

- 部分发型导出的 `_MaxSpread` 远高于常用范围（如 0.49，VaM 常用 ≤0.025），此前被当作米直接用于子发丝散布，导致头发炸成巨大光晕。现转换时将 `_MaxSpread` 限制在 0.03 m 以内（`HAIR_SPREAD_MAX`），子发丝与摆动幅度随之收敛。
- 说明：VaM 的卷发设置（卷发比例/频率/法线调整）不写入快照材质，而是在 VaM 的 `CSTesselate` 计算阶段烘焙进 `TessRenderParticles` 引导线坐标；转换器读取的就是这份已烘焙坐标。

### 材质反光 / 透明度手动调整（0.4.6）

- 左键单击模型上的材质：右侧材质面板自动展开并选中该材质、打开其调整项（左键拖动旋转超过 4px 不触发）；
- 查看页右侧材质面板每行新增「调」按钮：展开该材质的 **不透明度（0~100%）/ 粗糙度（0~1）/ 金属度（0~1）/ 反光强度（0~4×，作用于环境反射与染色高光）** 四个滑块；拖动即时生效，450 ms 后自动保存，状态显示「保存中… / 已保存 / 保存失败」。
- 「恢复默认」清除单个材质的调整；面板底部「重置材质调整」清除本模型全部调整；有调整的材质行显示蓝色圆点。
- 已调整的配置按材质名保存在模型目录 `data\models\<id>\materials.json`（`GET/PUT/DELETE /api/models/<id>/materials`），与模型绑定：重新打开、换浏览器或重启程序都会恢复；模型删除/替换沿用同一目录。
- 缩略图同样应用材质调整，调整后点「重新生成缩略图」可同步到卡片。

### 头发三档收拢滑条（0.4.13）

- **默认效果**：转换后的头发默认几何与提交 `3ded2c0`（0.4.9 重心插值、无默认收拢）逐字节一致；`Girl` / `Preview_June` 实测头部 POSITION 与索引完全相同，渲染 `s22t0_face.png` 与 `s17_face.png` 哈希一致。
- **每块头发三档滑条**：GLB 为每个头发系统写入 3 个 morph target（发根 / 发中 / 发尾）；查看页右侧材质面板里，**仅头发材质**（`hairNN_HairOpt_Instance`）的「调」中新增「发根 / 发中 / 发尾」三条 **−100%～+100%** 滑条（可收拢也可扩散），非头发材质不显示。
  - 三档采用 Bernstein 权重 `(1−λ)² / 2λ(1−λ) / λ²` 划分头发长度，各自把该段发丝向主导引导线收拢；三档全 100% 时整根发丝完全收束到主导引导线，默认 0% 保持与 3ded2c0 完全一致。
  - 配置按材质持久化到 `models\<id>\materials.json` 的 `root` / `mid` / `tip` 字段（0～1，带校验），重新打开/重启恢复，缩略图同步生效。
- 说明：GLB 因 3 个 morph target 变大（`Girl` 约 89.4 MB、`Preview_June` 约 110.8 MB），转换约 30 / 41 秒。

### 右键隐藏后定位高亮（0.4.15+）

- 右键单击材质隐藏后，材质面板自动展开（若折叠）、清空搜索筛选、展开所在分组，并平滑滚动到该材质行居中；该行橙色高亮约 2.8 秒（左侧橙条 + 暖色材质名），同时复选框取消勾选、行变暗。

### 不透明度与反光解耦（0.4.15+）

- 降低材质不透明度时，反光不再跟着变淡：调过某材质「不透明度」后，查看页会为它叠加一层只输出反光的加色反射壳（不参与透明度混合，承担原本会被透明度削掉的那部分反光），底色按新透明度正常透出；`反光强度` 滑条独立控制反光强弱，便于调出塑料雨衣、眼球玻璃壳这类「半透明 + 强反光」质感。
- 没改过不透明度的材质不加反射壳，保持模型原始外观；把不透明度调到 0 时材质完全隐藏；反射壳只作用于非头发材质，随材质隐藏/环境光设置同步更新。

### 眼睛反射材质默认外观与反光精度（0.4.15+）

- 转换时自动识别眼睛反射壳材质（名字含 `reflect`、属于五官、透明/玻璃着色、漫反射为黑，且高光增强最强的那一个，如 `EyeReflection`），把一组实测观感较好的默认外观写入 GLB 材质 `extras.mbDefaults`：**不透明度 4%、粗糙度 0.21、金属度 0、反光强度 0.10×**。
- 查看页把这些值作为该材质的默认值：面板打开即显示这组数值且不算「已调整」；拖动滑条可正常覆盖并保存，点「恢复默认」回到这组默认值；该材质同时沿用加色反射壳（半透明仍保留反光）。
- 已导入的模型需重新导入（选「替换已有」）才会写入默认值；其他没有明显强反射壳的模型不受影响。
- **头发类材质**（分组为「头发」：各头发系统 `hairNN_HairOpt_Instance` 与头皮帽等）转换后默认外观为 **不透明度 100%、粗糙度 0.00、金属度 0.00、反光强度 0.07×**，同样写入 `extras.mbDefaults`，可在面板中覆盖或「恢复默认」回到这组值。
- `反光强度` 滑条（单材质与「组调」）步进由 0.05× 细化为 **0.01×**，便于微调反射强弱。

### 材质智能分组与手动分组（0.4.15）

- 查看页材质面板按 **头发 / 皮肤 / 衣服 / 五官 / 其他** 分组，组标题可折叠、显示数量；搜索时只显示命中的组并自动展开。
- 分组优先级：**手动分组（`materials.json` 的 `group`）> 转换器写入的 GLB 材质 `extras.group` > 名称兜底规则**。
  - 转换器 `p2c_to_glb.py` 按源材质名 + 着色器判断分组（`HairOpt`/scalp/头发 primitive → 头发；VaM 标准身体材质 → 皮肤；五官细节 → 五官；服装关键词 → 衣服；其余 → 其他），写入 GLB 材质 `extras.group`。
  - 皮肤组只含皮肤颜色身体材质（Legs-1 / Face-1 / Hands-1 / Torso-1 等）；眼睛、嘴唇、牙齿、舌头、指甲、睫毛、泪液、眼反射等归「五官」。
- 每组标题右侧「组调」可展开批量编辑器：不透明度/粗糙度/金属度/反光强度（头发组额外有发根/发中/发尾 -100%~+100%），拖动一次性写入本组全部材质；支持「重置本组」。
- 每个材质「调」编辑器顶部新增「分组」下拉框，可手动改分组并保存到 `models\<id>\materials.json`；`MaterialStore` 校验 5 个合法分组值。
- 说明：转换提示需要重新导入模型（选「替换已有」）才会写入；未重导仍按名称兜底。

### 主界面复制 / 粘贴材质参数（0.4.15+）

- 模型卡片悬停操作区新增两个按钮：**复制材质参数**（把该模型 `materials.json` 里调整过的材质参数复制到剪贴板）和 **粘贴材质参数**（应用到另一个模型上**相同材质 ID** 的材质）。
- 材质 ID 为 GLB 里的材质名（如 `m00_Face-1`、`hair00_HairOpt_Instance`）；目标模型没有对应材质 ID 的项会跳过并在提示中说明，目标模型其他材质的参数保持不变；同 ID 材质整项替换为复制来的参数。
- 无已复制内容或当前卡片就是复制来源时，粘贴按钮呈禁用状态；鼠标悬停可看到来源模型与项数。粘贴后若需同步卡片缩略图，点「重新生成缩略图」。
- 接口：`POST /api/models/<id>/materials/paste`。

### 头发长度接近 0 时的修复（0.4.15+）

- 部分模型（如只要头皮材质的 `happy h024 elf`）头发材质 `_Length` 为 `0/0/0.001`、`0/0/0` 或 `0.05~0.07`；`_Length` 现按 `dot(_Length, barycentric)` 语义保留三个分量，`max(_Length) < 0.03` 的头发系统视为不可见直接跳过（不会再因单分量 `_Length` 越界报错，全零同样跳过），0.05 以上的短发照常转换。

### 4K 贴图模型无法显示的修复（0.4.15+）

- 4K 贴图（4096×4096）数量多的“高精度”导出，一次性全部加载时显存占用可超过 2 GB，会导致画面空白、显卡进程崩溃或缩略图只有背景。现新增**贴图最大边长**设置（默认 **2048**，可调 256～8192）：转换时超过上限的贴图会按比例缩小（整数倍用 2×2 盒式均值），显存和模型体积都明显下降。
- **皮肤材质**（Legs-1 / Head-1 / Face-1 / Torso-1 / Hands-1 等）引用的贴图始终保留原始分辨率、不受上限缩小；与皮肤共用的贴图也一并保留。其他贴图（衣服、头发、五官、道具）按上限缩小。
- 该设置在「设置 → VaM 转换 → 贴图最大边长」中修改，只影响之后导入的模型；已导入的超大贴图模型请重新导入并选择「替换已有」。
- 命令行对应 `--max-tex N`（不传则保持原始尺寸）。

### 转换提速：多进程并行 + DXT 解码加速（0.4.15+）

- 贴图解码改为行查表实现（输出与原实现逐字节一致），贴图解码/PNG 合成、材质统计、头发展开改为多进程并行预取，失败会自动退回单线程。
- 实测 `happy h024 elf`（2048² 贴图，GLB 239 MB）从约 110 秒降到约 12 秒，`Preview_June`（110.8 MB）约 8 秒；并行与单线程产出的 GLB 哈希一致。
- 默认最多用 16 个进程；内存紧张时可在系统环境变量设 `P2C_JOBS=4`（设为 `1` 关闭并行）。

### 查看页键盘操作（0.4.15+）

- `W / S`：放大 / 缩小（效果等同鼠标滚轮）；`A / D`：左右平移；`Z / X`：上升 / 下降；方向键：旋转（等同左键拖动）。
- 按住 `Shift` 同时操作以上按键可加速约 2.5 倍。
- `G` 开关自动旋转，`R` 或双击画面复位视角，`Esc` 返回模型库；左键单击材质进入编辑，右键单击隐藏材质。

### 查看页背景色与材质分组下拉（0.4.15+）

- 查看页背景色支持自定义，优先级：**模型单独设置 > 主界面默认 > 内置深色渐变**。
  - 查看页右侧「光照 / 材质」面板顶部新增「背景色」：选颜色即时预览并自动保存到本模型；右侧标签显示当前颜色或「默认 #xxxxxx / 内置渐变」；有模型专属颜色时出现「跟随默认」按钮，点击清除本模型设置。
  - 主界面「设置 → 查看页 → 查看页默认背景色」可设置所有模型共用的默认颜色；点「使用内置渐变」则不指定颜色，恢复原来的深色渐变效果。
  - 模型专属背景色存 `models\<id>\background.json`，默认色存 `settings.json` 的 `viewerBackground`；缩略图按同样优先级应用背景色。
- 材质编辑器里的「分组」下拉框改为深色底浅色字，下拉选项不再白底浅字看不清。

## 运行与调试

```
publish\ModelBrowser.exe                        # 正常启动（数据目录 = exe 旁 data\，或设置中的 dataDir）
publish\ModelBrowser.exe --data=D:\some\dir     # 指定其他数据目录（优先于设置）
python tests\api_selftest.py                    # M1 回归：库/查看页/光照（隔离临时目录）
python tests\m2_selftest.py                     # M2：GLB 导入/统计/缩略图/重复/删除（隔离临时目录）
python tests\m2_ui_selftest.py                  # M2 界面：CDP 驱动主页面（队列、卡片、弹窗全链路）
python tests\m3_selftest.py                     # M3：设置校验/持久化、真实导出转换全链路、重复/取消/重试
python tests\m3_ui_selftest.py                  # M3 界面：设置模态框 + 转换队列进度/取消/重试按钮（CDP）
python tests\seed_sample.py                     # 重建 publish\data 的演示模型 Preview_June
```

- `tests\m3_selftest.py` / `m3_ui_selftest.py` 默认使用 `C:\Users\wekine\Desktop\Preview_June\Preview_June.assetbundle`（可用 `--export PATH` 指定其他 PersonToCUAMotion 导出）。
- 各测试通过 `MODELBROWSER_SETTINGS` 指向临时设置文件，不改动 `%LOCALAPPDATA%` 里的真实设置。
- 查看页路由：`/view/<id>`；缩略图模式：`/view/<id>?thumb=1`（固定 720×900 与内置默认光照）。
- 本地服务仅绑定 `127.0.0.1` 随机端口；页面注入会话令牌，所有 `/api/*` 无令牌返回 401。
- 若 WebView2 子进程在受限启动器/沙箱里立即崩溃（`ProcessFailed`），外壳会自动用 `--no-sandbox --disable-gpu` 重建一次 WebView2 并重载；正常桌面双击不走该分支。
- 日志：`data\logs\shell.log`（外壳/拖放/桥接）、`data\logs\server.log`（库/光照/导入/转换/缩略图摘要）、`data\logs\convert-<jobId>.log`（转换脚本完整输出）。关闭窗口会取消进行中的转换/缩略图并结束子进程树。

## 自测结果（2026-12-20）

`tests\m3_selftest.py`（真实 `Preview_June.assetbundle`，默认参数，转换约 27 秒）：

```
PASS  health stage=M3 version=0.4.1
PASS  settings defaults, detected python=python.exe browser=chrome.exe
PASS  settings POST persists to disk, 12 invalid payloads -> 400, auth enforced
PASS  dataDir change reports pending (restart required)
PASS  .assetbundle without .p2c and lone .p2c folder fail with clear errors
PASS  missing conversion script -> failed '找不到转换脚本：scripts\p2c_to_obj.py'
PASS  real export converted in 26.7s: progress=82 events, statuses -> ready, temp cleaned
PASS  model.json p2c name=Preview_June tris=1367050 bytes=70725196 thumbnail 720x900 sha ok
PASS  .p2c folder pairs with sibling .assetbundle; cancel cleans temp
PASS  converted duplicate pauses, cancel keeps 1 model and cleans temp
PASS  running conversion cancelled in 0.3s, temp cleaned
PASS  retry converted + replaced existing model (same id, lighting preserved)
PASS  settings and p2c model persist across restart
ALL M3 SELFTESTS PASSED
```

`tests\m3_ui_selftest.py`（headless Chrome CDP，桥接桩 + 真实导出）：

```
PASS  library page loaded with bridge stub
PASS  settings modal shows defaults + detected paths
PASS  invalid setting shows inline error: 字段 hairDensity 超出范围（1～40）
PASS  settings saved from modal -> API + disk updated
PASS  reset fills defaults without saving; cancel keeps saved settings
PASS  converting row shows stage/label/percent/cancel: GLB 网格 1/46 | 1 / 82 · 1%
PASS  .assetbundle conversion -> ready + VaM card with thumbnail: VaM274,420 三角面·26.9 MB
PASS  cancel from queue -> cancelled row + retry button, temp cleaned
M3 UI SELFTEST PASS
```

回归：`tests\api_selftest.py`（M1，14 项）、`tests\m2_selftest.py`（M2，9 项）、`tests\m2_ui_selftest.py`（M2 界面，8 项）在 M3 版本上全部通过。

截图：`docs\m3-main.png`（转换完成后的 VaM 卡片与队列）、`docs\m3-settings.png`（设置模态框）。

## 目录

```
scripts\
  p2c_to_obj.py                 PersonToCUAMotion 快照解析 + --glb-only（只导出 GLB）
  p2c_to_glb.py                  GLB 导出（PBR 材质、头发细分）
src\ModelBrowser\
  Program.cs                    入口、--data=、读取设置里的 dataDir、退出时释放服务
  AppSettings.cs                设置模型 + %LOCALAPPDATA%\ModelBrowser\settings.json 读写/清洗
  Shell\MainForm.cs             WebView2 宿主、消息桥、原生文件框、拖放日志、崩溃自动降级
  Server\LocalServer.cs         路由、静态页与 /view/<id>、令牌校验、全部 API（含 /api/settings）
  Services\AtomicFile.cs        原子写 JSON
  Services\LibraryStore.cs      扫描 data\models、模型摘要、重命名
  Services\LightingStore.cs     光照配置读写、校验、优先级解析
  Services\GlbInspector.cs      GLB JSON 块统计
  Services\ImportService.cs     GLB/assetbundle 导入队列、转换调度、取消/重试、判重、缩略图队列
  Services\ConverterRunner.cs   调用 Python 转换、解析 PROGRESS/OUTPUT_DIR、超时与进程树清理
  Services\PythonLocator.cs     Python 3 定位与可用性检测
  Services\ThumbnailService.cs  headless 截图（独立临时目录、取消/超时、重试）
  Services\RecycleBin.cs        SHFileOperationW 送回收站
  Services\BrowserLocator.cs    Chrome / Edge 定位（支持设置路径）
web\
  index.html / css\app.css / js\app.js        模型库主页 + 导入队列（进度/取消/重试）+ 设置模态框
  viewer.html / js\viewer.js                  查看页（光照/材质面板、缩略图模式）
  libs\three.min.js, GLTFLoader.js, OrbitControls.js
tests\
  api_selftest.py、m2_selftest.py、m2_ui_selftest.py    M1/M2 回归
  m3_selftest.py、m3_ui_selftest.py                     M3 后端/界面自测
  seed_sample.py                                        生成 publish\data 的演示模型
publish\ModelBrowser.exe + web\ + scripts\
data\tmp\sample.glb             开发期测试夹具（Preview_June GLB）
docs\                           m0~m3 截图
```
