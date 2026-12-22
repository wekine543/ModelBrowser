# ModelBrowser 模型浏览器

本地离线的 3D 模型库与动作库 + 查看器：把 VaM CUA 导出（`.assetbundle` + 同名 `.assetbundle.p2c`，或新版单文件 `.assetbundle`）和 `.glb` 收进一个数据文件夹，后台自动转换/入库并生成缩略图，用缩略图网格浏览、查找，点开即可查看并调节光照；Timeline 动作（`.p2cm`）独立收进另一个动作库，可在任意旧格式 CUA 模型上套用。

- 当前进度：**M3 完成 + 0.4.15 材质智能分组/组调/手动分组（头发/皮肤/衣服/五官/其他）**（M4 收尾待做）
- 方案文档：[`开发设计文档.md`](开发设计文档.md)
- 运行：双击 `publish\ModelBrowser.exe`（单文件，需要 .NET 8 WindowsDesktop 运行时；WebView2 运行时由系统 Edge 提供；转换需要本机 Python 3）

## 使用

1. 双击 `publish\ModelBrowser.exe`。数据目录默认在 exe 旁的 `data\`（可在「设置」里改，重启生效）。
2. 把文件拖进窗口（可一次多个），或点「导入文件…」：
   - **`.glb`**：直接入库并生成缩略图。
   - **`.assetbundle`**（PersonToCUAMotion 导出）：支持两种形态——
     - 完整导出：同目录有 `<名称>.assetbundle.p2c\snapshot.p2cn`（只拖 `.assetbundle.p2c` 文件夹也可以，会自动配同名的 `.assetbundle`）；
     - 新版单文件资源包：不带 `.p2c` 文件夹，模型/贴图/材质全在 `.assetbundle` 内（文件头为 `UnityFS`），直接拖入即可。
     后台调用 Python 转换出 GLB 再入库；原始 `.assetbundle/.p2c` 不复制进库。
   - **`.p2cm`**（PersonToCUAMotion 录制的动作文件）：只导入动作本身，存入独立的**动作库**（`data\motions\<id>\`，不依赖也不改动任何模型）；可以单独拖入一个 `motion_*.p2cm`，详见下方「动作库」。
3. 右下角「导入队列」实时显示阶段：`排队中 → 转换 GLB（明细行/百分比进度条） → 写入模型库 → 生成缩略图 → 导入完成`；失败显示错误原因。进行中任务可点「取消」（会立即结束 Python 进程树并清理临时文件），失败/已取消任务可点「重试」。
4. 再次拖入相同模型会弹窗询问「取消导入 / 替换已有」（保留原 id、名称和专属光照，只换模型并重生成缩略图）。
5. 卡片悬停可重命名、重新生成缩略图、删除（整个模型文件夹送 Windows 回收站）。
6. 顶栏「设置」可调：Python 路径（留空自动探测，显示当前生效路径）、头发细分密度（默认 10）、发丝采样点数（默认 48，4～96，越大越顺滑）、发丝宽度 mm（0=自动）、每簇头发骨骼数（默认 12，4～32，越大弯曲越细腻）、头发最多骨链数（默认 48，8～192，越大相邻发束越独立）、曲面平滑（默认开，减少低模轮廓折线）、镜像 X 轴、贴图上下翻转、无进度超时（默认 300 秒）、最长时限（默认 900 秒）、缩略图浏览器路径、数据目录。设置保存在 `%LOCALAPPDATA%\ModelBrowser\settings.json`（可用环境变量 `MODELBROWSER_SETTINGS` 覆盖路径），保存后对下一次转换/截图立即生效；数据目录修改在下次启动生效。
7. 缩略图光照与查看页同优先级（模型专属 > 全局默认 > 内置棚拍）：在查看页调好光并保存后，点缩略图上的「重新生成缩略图」即按当前生效光照重画；改全局默认不会自动重画旧缩略图。
8. 查看页材质面板：右下「保存当前状态」可把当前已勾选的材质保存为一个命名状态（仅显示已勾选材质；同名覆盖，每个模型最多 20 个）；画面正上方「材质状态」栏列出「全部」与已保存状态，点一下快速切换，状态右侧 × 可删除；**已选中的状态再点一下可就地重命名（Enter 确认 / Esc 取消，重名会提示且不修改），按住状态标签左右拖动可调整顺序（拖动时标签变为虚线淡影并跟随鼠标显示浮动虚影）**；已保存状态与面板折叠状态按模型持久保存在模型目录 `viewer.json`（重启程序或换浏览器都不丢；浏览器 localStorage 仅作本地缓存）；每次进入查看页默认回到「全部」显示，与缩略图画面一致，隐藏材质只在本次查看内有效。
9. 查看页右键单击模型上的材质即可隐藏该材质（自动同步右侧复选框、计数、隐藏配置与状态高亮，底部提示「已隐藏：名称」）；右键拖动仍为平移，不会误隐藏；隐藏后的材质在右侧面板重新勾选或点「全部显示」恢复。
10. 查看页底部有「动作」栏：有骨骼的旧格式 CUA 模型左侧显示本模型自带的动作标签（GLB 内嵌动画）；右侧「动作库」下拉列出独立动作库（`data\motions`）里的全部动作，选择后可套用到当前模型并循环播放/暂停。
11. 主界面右上「模型 / 动作」页签分开管理两个库：动作页签展示动作卡片（名称、帧数、时长、来源模型/文件、导入时间），支持搜索、重命名、删除（动作文件夹送 Windows 回收站）；空状态和顶栏「导入文件…」（文件框已含 `.p2cm`）都可导入动作。动作与模型解耦：删除模型不会删除动作；导入带动作的旧格式模型时其内嵌动作会自动同步进动作库（已有库内模型第一次启动新版本也会自动迁移），也可只导入单独的 `.p2cm`。

## M3 已实现

| 项 | 状态 | 说明 |
|---|---|---|
| 转换脚本迁入 | 完成 | `scripts\p2c_to_obj.py`、`scripts\p2c_to_glb.py`（来自 P2cConverter）；`p2c_to_obj.py` 新增 `--glb-only`：只导出 GLB（跳过 OBJ / MTL / 贴图写出 / 网页查看器），保留 `OUTPUT_DIR` / `PROGRESS` 协议与原项目行为不变 |
| `.assetbundle` 导入 | 完成 | 队列任务先 `converting`（解析 `PROGRESS` 行驱动进度、`OUTPUT_DIR` 定位 GLB），再走 GLB 统计/判重/入库；`model.json.sourceType="p2c"`，名称取 `.assetbundle` 前缀 |
| 转换进程管理 | 完成 | `ConverterRunner`：独立临时目录 `data\tmp\job-<id>\`；按设置的空闲超时 / 最长时限杀进程树；取消立即杀进程树；完整日志写 `data\logs\convert-<id>.log`；任何失败/取消/完成后清理临时目录；启动时清理超过 24 小时的 `job-*`/`thumb-*` |
| 队列操作 | 完成 | `POST /api/import/jobs/<id>/cancel`（排队/重复等待直接取消并清理，转换中杀进程树）、`POST /api/import/jobs/<id>/retry`（失败/已取消重新入队） |
| 设置 API/页面 | 完成 | `GET/POST /api/settings`：数值范围与路径校验（非法返回 400 中文原因）；返回当前生效/自动探测的 Python 与浏览器路径、数据目录待重启提示；前端模态框支持「恢复默认（仅填表）/取消/保存」与行内错误 |
| 输入校验 | 完成 | `.assetbundle` 无 `.p2c\snapshot.p2cn` 且不是单文件资源包（UnityFS 头）时立即失败并提示；`.p2c` 文件夹自动配对同名 `.assetbundle`，找不到则明确报错 |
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

- 模型卡片悬停操作区新增两个按钮：**复制材质参数**（把该模型 `materials.json` 里调整过的材质参数、查看页保存的材质状态，以及查看页的头发物理参数一起复制）和 **粘贴材质参数**（应用到另一个模型上**相同材质 ID / 相同材质名**的材质、状态与头发）。
- 材质 ID 为 GLB 里的材质名（如 `m00_Face-1`、`hair00_HairOpt_Instance`）；目标模型没有对应材质 ID 的项会跳过并在提示中说明，目标模型其他材质的参数保持不变；同 ID 材质整项替换为复制来的参数。
- 材质状态（查看页「材质状态」栏保存的标签，即“只显示哪些材质”）也会一并复制：粘贴时按状态名写入目标模型（同名状态原地覆盖，不同名追加，保留目标已有其他状态、隐藏配置和面板折叠状态）；每个状态的可见材质名只保留目标模型上也存在的同名材质，一个都匹配不上的状态整条跳过并提示。只复制材质参数或只复制材质状态都可以。
- 头发物理参数（查看页 `viewer.json` 的 `hair`）：全局参数（重力、重量、空气阻力、刘海摆幅、碰撞反弹、头部碰撞半径、身体碰撞半径）全部复制；每个头发材质的**刚性曲线**按材质 ID 对应复制到目标模型上同名的头发材质（`hairNN_...`），目标模型没有该头发材质 ID 的曲线跳过并提示，其他头发材质原有曲线保留。目标模型没有任何头发材质时只提示未套用头发物理参数。只复制/粘贴头发参数也可以。
- 无已复制内容（既无材质参数、材质状态也无头发物理参数）或当前卡片就是复制来源时，粘贴按钮呈禁用状态；鼠标悬停可看到来源模型、项数与状态数、头发物理参数（含刚性曲线条数）。粘贴后若需同步卡片缩略图，点「重新生成缩略图」；材质状态与头发物理参数在进入查看页时生效。
- 接口：`POST /api/models/<id>/materials/paste`（请求体可带 `states: [{name, visible: []}]`、`hair: {...}`、`sourceId`，返回额外含 `statesApplied / states / statesSkipped / statesMissing` 与 `hairApplied / hairSkipped / hairCurvesApplied / hairCurveMaterials / hairCurvesUnmatched`）；不传 `hair` 的旧请求保持不变。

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

### 新版单文件资源包支持（0.4.16）

新版导出不再带 `.p2c` 文件夹，模型、贴图、材质全部打进一个 `.assetbundle`（UnityFS 单文件资源包）。现可直接拖入导入并转为 GLB：

- 新增 `scripts\assetbundle_to_glb.py`：读取 UnityFS 资源包 → 解压 SerializedFile（版本 17、类型树 blob 格式）→ 解析 GameObject / Transform 层级、Mesh（16bit 顶点、多 UV 通道、顶点色）、MeshRenderer / MeshFilter、Texture2D（DXT1/DXT5 Crunch 等）与 Material（新版 `P2C/*` 着色器自动映射回原有材质体系），再复用现有 `export_glb` 输出 GLB。
- 贴图解码依赖 `scripts\vendor\texture2ddecoder\`（MIT，自带 cp313-win_amd64 扩展）；`p2c_to_obj.py`、`p2c_to_glb.py` 同步支持该格式。
- 新版头发是普通三角网格（顶点色表示发色）：按顶点对还原为发丝带宽度（默认 0.45 mm，可用设置里的「发丝宽度 mm」调整），缺少法线时自动平滑；材质含 `HairOpt` 的网格走同一套头发处理。
- 新着色器映射：`VaMSubsurfaceOpaque` / `VaMSubsurfaceCTF` / `VaMSubsurfaceTransparent` / `VaMHairScalp` / `VaMHairOptRibbon` → 对应旧版 `Subsurface` / `Hair` 着色器；`_SpecGlossTex` 自动拆出 `_SpecTex` 与虚拟 `_GlossTex`（均值灰度作粗糙度）。
- 实测 `Preview_Komi_standalone.assetbundle`（21.3 MB，2018.1.9f2）：48 个网格、38 个材质、29 张贴图，GLB 51.2 MB（783,962 顶点 / 796,106 三角面），转换约 8～9 秒；脸、眼镜、灰发、上衣、裤子、凉鞋外观正常。

#### 单文件精度 / 视觉对齐旧版（0.4.16+）

对比 `Preview_June_standalone` 与旧版 `Preview_June` 发现单文件转换有明显三角面，原因与修复：

| 问题 | 原因 | 修复 |
|---|---|---|
| 皮肤、衣服到处是三角折面 | 有法线贴图但没有 `TANGENT`，渲染器只能用逐三角面的屏幕导数估算切线基，相邻三角面法线贴图光照不连续 | `p2c_to_glb.py` 新增 `compute_tangents`：按 UV 导数累积并正交化每顶点切线，带法线贴图的材质导出 glTF `TANGENT`（新旧格式都生效） |
| 轮廓比旧版粗糙 | 单文件包材质名被重命名为 `M_xxx`，旧版按材质名（`face-1`/`legs-1`/`fabric`…）触发的 Phong 曲面细分全部跳过 | 单文件材质标记 `smooth=True`（头发除外），沿用同一套 Phong 细分；旧格式仍按原材质名判断 |
| 头发发白、偏灰 | 头发网格顶点色按 sRGB 存储，直接写入 glTF `COLOR_0`（约定线性）显得很亮 | 导出 `COLOR_0` 时 sRGB→线性；头皮 `hairTint` 同样取线性均值 |
| 皮肤被贴图上限缩小、分组全进「其他」 | 材质名丢失后分组推断失效 | 单文件材质带 BodyAtlas 贴图标记为「皮肤」（保留原始分辨率），头发相关标记为「头发」 |

实测 `Preview_June_standalone`（2048 贴图上限）：旧版 43 draw / 110,686 顶点 / 204,034+1,119,070 三角 / 110.8 MB；修复后单文件 60 draw / 2,347,866 顶点 / 359,272+2,091,302 三角 / 129.0 MB；脸部特写与旧版观感接近（肤色平滑、棕色长发）。旧版 `Preview_June` 回归：43 draw / 110,686 顶点 / 1,323,104 三角 / 112.4 MB（仅新增切线，画面不变）。

#### 查看页加载过渡（0.4.16+）

进入查看页后不再干等 2 秒左右：先显示对齐的半透明缩略图遮罩（居中主体 + 两侧羽化，底色为纯色/渐变，不再使用放大虚化的缩略图背景），底部是加载进度提示（「正在加载模型… 42%」进度条 →「正在准备画面…」）。

- 模型与模型自带背景色：加载遮罩的背景优先使用模型/全局默认背景色（`background.json` → 设置默认 → 内置渐变），没有自定义色时才用模糊缩略图背景；模型渲染出来后的淡出全程保持该背景色，不会闪回默认深色背景。
- 对齐交叉淡出：模型下载解析并渲染出第一帧后，按缩略图与当前窗口的相机取景距离比例对齐缩略图，与真实模型重合；随后缩略图约 0.55 秒淡出并移除，视角操作在揭示前暂时禁用，避免提前拖动导致错位。
- 揭示瞬间只让对齐缩略图淡出，背景层底色与查看页一致，不会出现放大虚化的人物背影或虚化大图闪现。
- 无缩略图或加载失败时回退为纯背景 + 提示/错误框；缩略图生成模式（`?thumb=1`）不显示遮罩。
- 实现：`web/viewer.html`（`#loadVeil` 结构与样式）、`web/js/viewer.js`（进度回调、`veilAlignScale` 对齐、`revealVeil`、`applyVeilBackground` 跟随背景色）。
- 每次进入查看页固定从「全部」材质状态开始（忽略上次保存的隐藏材质并清空该模型的隐藏配置），确保揭示后的画面与缩略图一致；已保存的状态标签和面板折叠状态仍照常读取。

#### 独立动作库与旧格式 CUA 动作（0.4.16+）

旧格式导出（带 `.p2c` 文件夹）里的 `motion_*.p2cm` 动作仍可连同蒙皮一起转进 GLB 播放；同时**动作库与模型库完全分开管理**：动作单独保存在 `data\motions\<id>\`（`motion.json` 元数据 + `motion.bin` 归一化数据），不再依赖源模型 GLB；只导入一个 `.p2cm` 文件也能进动作库并套用到任意有骨骼的旧格式 CUA 模型（单文件资源包不参与动作）。

- **带动作导出**：`p2c_to_glb.py` 读取 `snapshot` 的 80 根骨骼、绑定矩阵与权重；`motion_*.p2cm`（Timeline 录制的 67 根身体骨骼世界变换）生成 glTF `skins` + `animations`，非录制骨骼（眼睛/下颌/舌头）跟随最近录制祖先（如 `head`）。
- **无动作也导出蒙皮**：所有旧格式 CUA 即使没有本地 `motion_*.p2cm`，也会导出骨骼蒙皮和 `nodes[0].extras.mbRig = {bones, parents}`，供动作库重定向；GLB 会比静态版多 `JOINTS_0/WEIGHTS_0`（约 +20 字节/顶点）。
- **独立动作库**：`Services\MotionStore.cs` 解析 `.p2cm`（`P2CZ` LZ4 分块 + FNV 校验 + `P2CBONES1`，按 67 根身体骨骼通道顺序取每帧世界旋转与 hip 位移，`restHip` 取首帧 hip 位置）并写入 `data\motions`；导入相同文件按 SHA-256 去重。解析时把 VaM 原始世界坐标转换成与 GLB 导出一致的镜像空间（hip x 取反、四元数 y/z 取反，对应 `--mirror-x` 默认开启），与模型一起转换出的内嵌动作姿态一致（仅差源模型锚点旋转约 1～2°，根节点基准取目标模型静止髋位置）；旧版本导入过的独立 `.p2cm` 动作在首次启动时自动原地镜像修正一次（记录 `mirrored=true`）。已有库内旧格式模型 GLB 里的动画在首次启动时自动提取迁移（记录模型 GLB 指纹避免重复扫描），新导入/替换带动作旧模型也会自动同步；之后删除/替换模型不影响已入库动作。查看页动作库下拉不再读取模型 GLB。从 GLB 提取的动作同时记录源骨骼绑定姿态世界旋转（`motion.bin` 格式 `MBMOT002` 的 `restRot` 段，API 每根骨骼带 `rest`）；查看页目前仍按世界旋转重定向（见下条与设计文档 33.2/33.3），该字段现仅随数据保存。
- **接口**：`GET /api/motions`（列表：id/名称/帧数/时长/来源模型/来源文件/来源类型）、`GET /api/motions/<id>/data`（67 根骨骼世界旋转与 hip 位移）、`POST /api/motions/<id>/rename`（`{name}`）、`DELETE /api/motions/<id>`（整个动作文件夹送 Windows 回收站）；`POST /api/import/paths` 接受 `.p2cm` 文件（队列任务 `kind=motion`，完成后带 `motionId/motionName`，重复文件给出「已存在」提示）。
- **主界面动作库页签**：右上「模型 / 动作」切换；动作卡片展示名称、帧数、时长、来源模型/文件、导入日期，悬停可重命名、删除；搜索按名称/来源过滤；「导入动作…」空状态按钮与顶栏「导入文件…」共用桌面文件选择框（过滤器新增 `.p2cm`），拖放提示也已加入 `.p2cm`。
- **动作背景音乐（BGM）**：在「动作」页签把音乐文件（mp3 / wav / ogg / m4a / aac / flac / opus）拖到动作卡片上即可绑定，卡片显示 `♪ 音乐名`；已有音乐时拖入会询问是否替换，点卡片音符按钮也可选择音乐，点徽条 `×` 解除；音乐保存在 `data\motions\<id>\bgm.*`。查看页加载该动作开始播放时，音乐自动同步循环播放，动作栏右侧显示曲名与音量滑块（暂停/继续、切换动作时自动启停，音量记忆在当前会话）；模型自带动作对应的动作库记录绑定音乐后同样生效。详见设计文档 35。
- **查看页重定向**：底部「动作库」下拉按来源模型分组列出动作库全部动作（自动排除由当前模型提取的动作，避免与自带动作重复）；选择后用源动作的**世界骨骼旋转** + 目标模型的骨骼局部偏移重建 FK（hip 位移按目标/源 hip 高度比缩放，独立 `.p2cm` 的源 hip 取首帧位置），非录制骨骼按目标绑定矩阵跟随；不同身材比例也能套用。若目标模型的静止姿态（旧快照为抓取时的舞姿）与源静止姿态差很多，肩/肘混合区会出现折叠（详见设计文档 33.2、33.3）。加载过的动作会作为「来源模型 · 动作名」标签加入「动作」栏，可和自带动作互相切换、暂停/播放。
- **兼容性**：需要模型是 80 根标准 VaM 人体骨骼（旧格式 CUA）；只驱动身体骨骼（手指/脚趾有数据，表情/眼球、软组织、衣服与头发物理不驱动，头发随 `head` 移动）。
- **旧模型需重新导入**：本版本之前导入的库内模型 GLB 没有骨骼蒙皮/`mbRig`（动作库下拉会提示「需重新导入此模型」），把原始旧格式导出（`.assetbundle` + `.p2c`）重新拖入替换即可；作为动作来源的旧模型（如 Girl）无需重新导入，现有 GLB 里的动画即可被读取。
- **实测**（Girl → 旧格式 Preview_June）：动作姿态与 Girl 原动作一致；Preview_June 的绑定姿态是抓取时的舞姿（右臂上举），`rCollar/rShldr` 混合区有 696/7928 条边异常（Girl 对照 9）。曾改为按源静止姿态增量重定向（`q_src × inv(rest_src) × rest_tgt`）：异常边降到 28，但模型保留自身举臂静止姿态，动作与源姿态相差 133～176°（`rShldr 141.8° / rForeArm 133.6° / rHand 175.8°`），动作不对；已回退为世界旋转重定向，详见设计文档 33.3。
- **肘部弯折优化（DQS / 权重收紧 / 修正形态键 / 前臂扭转骨）**：查看页对皮肤和服装材质默认启用保体积蒙皮（DQS），肘部过渡带运行时收紧到 ±2 cm，T-pose 模型自动生成 `elbow_bend_r/l` 修正形态键（弯曲 90°~120° 时外侧突出鹰嘴、内侧收出褶皱、上臂轻微隆起），并加 `__twist_r/l` 辅助骨分担前臂自转；`?dqs=0` 可关闭 DQS 对比。`scripts\glb_weight_audit.py` 可只读审计任意 GLB 的权重（每顶点影响数、权重和、肘部过渡带宽）。详见设计文档 34。

## 运行与调试

```
publish\ModelBrowser.exe                        # 正常启动（数据目录 = exe 旁 data\，或设置中的 dataDir）
publish\ModelBrowser.exe --data=D:\some\dir     # 指定其他数据目录（优先于设置）
.\publish.cmd                                   # 一键发布：编译 exe + 同步 web\ 与 scripts\ 到 publish\（data\ 不动，自动重启实例）
.\publish.cmd -FrontendOnly                     # 只同步前端 web\ 与 scripts\（改页面/脚本时用，约 1 秒）
.\publish.ps1 -NoRestart                        # 完整发布但不自动重启
python tests\api_selftest.py                    # M1 回归：库/查看页/光照（隔离临时目录）
python tests\m2_selftest.py                     # M2：GLB 导入/统计/缩略图/重复/删除（隔离临时目录）
python tests\m2_ui_selftest.py                  # M2 界面：CDP 驱动主页面（队列、卡片、弹窗全链路）
python tests\m3_selftest.py                     # M3：设置校验/持久化、真实导出转换全链路、重复/取消/重试
python tests\m3_ui_selftest.py                  # M3 界面：设置模态框 + 转换队列进度/取消/重试按钮（CDP）
python tests\seed_sample.py                     # 重建 publish\data 的演示模型 Preview_June
```

- 发布脚本：双击仓库根目录 `publish.cmd` 即可一键更新 `publish\`：先 `dotnet publish` 到临时目录（不产生半成品），仅关闭正在运行的 `publish\ModelBrowser.exe`，再把 exe、`web\`、`scripts\` 镜像到 `publish\`（清理过期文件），`publish\data\` 用户数据永不改动，完成后按原命令行参数重启被关闭的实例；支持 `-FrontendOnly` 快速同步前端/脚本、`-NoRestart` 只更新不重启。`publish.ps1` 需 UTF-8 BOM（Windows PowerShell 5.1 才能正确读中文）。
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
  Services\ImportService.cs     GLB/assetbundle/.p2cm 导入队列、转换调度、取消/重试、判重、缩略图队列
  Services\MotionStore.cs       独立动作库（data\motions）：P2CZ/P2CBONES1 解析、迁移模型内嵌动作、改名/删除/读取负载
  Services\GlbMotionStore.cs    旧格式 GLB 内嵌动画读取（供动作库迁移/同步）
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

## 头发物理（布娃娃式粒子链）

- 旧格式 CUA 模型转换时，导出器把每个头发系统按发根聚成最多 48 条链、每条 12 根合成骨骼（挂在头部，`hairNN_cXX_bY`），发丝顶点按弧长蒙皮到相邻两根骨骼，元数据写入 GLB `nodes[0].extras.mbHair`；稀疏发束（引导数 < 250，如刘海/鬓角/头顶层）自动加密细分并略放宽丝带，避免变成稀疏细线。
- 查看页加载带 `mbHair` 的模型后显示「头发物理」开关与「参数 ▾」面板：重力（0~3×）、新增「头部碰撞半径」「身体碰撞半径」两个滑杆（默认 1.00×），分别缩放头部椭球+颈胶囊与胸/腹/臀椭球+肩/锁骨/手臂胶囊的碰撞半径，用来微调头皮/背部穿模或头发被推离身体的程序；头发刚性改为按头发材质单独设置的「刚性曲线」：在每个头发材质（hair00/hair01/…）的「调」面板中，沿发长设 5 个控制点（发根、25%、50%、75%、发尾），可在画布上直接拖动，点间用单调三次 Hermite 插值（PCHIP，平滑且不过冲）并按链条弧长均匀取用，各头发材质互不影响；关节驱动强度在 80% 以上通过双重 smoothstep 将剩余柔度平滑压到 0（95% 已很硬、99% 几乎完全刚性），100% 处连续过渡为硬锁定（零逆质量、不参与积分/碰撞/弯曲投影与下方发段的约束耦合，始终精确保持随头旋转的原造型），因此把发根到 75% 一段拉满 100% 即完全不受物理影响；每个材质曲线独立保存在 `viewer.json` 的 `hair.curves`（按头发系统编号索引）；每个滑杆旁都有「×2」按钮，点一下把该参数的可调上限翻倍（上限保存在本地）；重量（0.1~3× 起，越大越沉稳、越难被小动作甩动）、空气阻力（0~4×）、碰撞反弹（0~100%）、刘海摆幅（0~2×）；头发刚性曲线已移到各头发材质的「调」面板中单独设置（默认 12% / 8.5% / 5% / 2.5% / 0%），参数按模型保存在 `viewer.json` 的 `hair` 字段。
- 头发运动采用能量稳定的杆链模型（CPU 版，Three.js/WebGL 可直接运行，无需 WebGPU）：每条发链是一串带质量的质点，发根钉在头部、其余质点保留惯性；每步先积分重力与空气阻力，再做内部阻尼，然后把刚性滑块解释为“朝随头部旋转的静止造型目标位置”的独立弹簧（刚性全 0 = 无回正力、重力 1× 自由垂落）；Cosserat 杆式弯曲刚度约束与刚性滑杆解耦：主发链始终保留很弱的基础抗弯记忆，并在局部折角超过约 32° 时增强抗折（防止零弯曲软绳在肩上折返成环/打结），每次弯曲修正的关节位移限制在较短发段弧长的 30% 以内（避免快速动作/姿态瞬变时线性化牛顿步过冲导致发链爆炸）；不再用系统编号/链长/朝向等隐藏启发式给任何发束强制形状记忆或减弱重力——所有发链（含 system 1/2 的刘海、侧发层）的形状保持完全由用户的刚性曲线控制，曲线全 0 时全部按 1× 重力自由垂落，仅长度不足 5 cm 的极短绒毛/碎发链直接刚性跟随头部；长度约束用线性化 SHAKE（三对角线性系统 O(n) 求最小范数修正，发根无限质量），任意 4~32 骨都能保持段长且不抬升质心。头发顶点在导出时按各自弧长位置绑定到链上对应骨骼，发链中心线按簇内最长发丝的实际弧长构建（旧版按平均长度会把可见发尾 10cm 以上刚性绑在末端 1~2 根骨骼上，导致发尾像硬棍一样翘起）；碰撞后接触法向取最终碰撞投影方向，采用无弹性法向响应 + 库仑摩擦（「碰撞反弹」默认 0，映射 25%→约 2%、100%→30%）。身体碰撞体采用按真实衣物轮廓尺寸拟合、绑定到对应骨骼的解析体：chest 椭球（胸背）、abdomen2 椭球（腰腹）、hip 椭球（裙臀）、neck→head 胶囊、lCollar→lShldr / lShldr→lForeArm / lForeArm→lHand 胶囊及肩头球（肩袖/上臂），全部只留 5mm 皮肤边距。躯干/肩臂碰撞体对所有关节使用完整体积半径——静止原造型里本来就嵌在衣服/肩膀里的发束会被推到真实表面外，不再停留在身体内部造成穿模；只有头部椭球保留 1.5% 半径的静止深度容差，避免把从头皮长出的发根推出头皮造成发根折角。碰撞后接触法向取最终碰撞投影方向。
- 单文件资源包不含头发骨骼；旧格式模型需重新导入（拖入 `.assetbundle` 连同 `.p2c` 并替换）才能获得头发物理。头发骨骼精度在「设置」里调整（每簇骨骼数 / 最多骨链数），修改后需重新导入模型重新生成头发骨骼才生效。旧版导出的模型发链比可见发丝短（发尾 10cm 以上没有独立骨骼），需用新版转换器重新导入才能获得覆盖全长发丝的发链与按弧长蒙皮。
- 性能：长卷发模型（如 432 条发链 / 1 万多根头发骨骼）的物理计算在 Web Worker 中多线程并行（`web/js/hair-worker.js`，默认至多 6 线程、按关节数均衡切片），头发骨骼脱离场景图并由自定义 `Skeleton.update` 只更新身体骨骼，Worker 返回的蒙皮矩阵直接写入 `boneMatrices`；Worker 不可用或出错时自动回退到主线程计算。实测 10368 根头发骨骼的模型由约 21 fps 提升到约 155 fps。调试参数：`?hairworker=0` 禁用 Worker、`?hairworkers=N` 指定线程数、`?hairfreeze=1` 冻结物理步进、`?debug=hair` 暴露 `window.__MB_HAIR`；`window.__MB_HAIR_WORKER_INFO()` 查看线程/帧状态。
