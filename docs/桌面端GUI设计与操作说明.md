# Z30 修图工作台 — 桌面端设计与操作说明

> 适用范围：桌面端 PyQt6 应用（入口 `python -m photo_tool.gui`）。
> 用途：设计说明 + 逐按钮操作手册，供移交其他工具继续开发。
> 代码主文件：`src/photo_tool/gui/main_window.py`（主窗口）、`widgets.py`（画布/胶片条/卡片）、`panel.py`（滑块/分组/曲线）、`workers.py`（后台线程）、`ai_dialog.py`（AI 对话框）、`theme.py`（配色与 QSS）、`deepseek.py`（AI 接口）。

---

## 1. 概述与定位

Z30 修图工作台是一个面向 RAW / JPG 照片的本地挑选 + 修图工具，桌面端基于 **PyQt6**，AI 能力通过标准库 `urllib` 直连 DeepSeek 兼容接口（不新增第三方依赖）。

核心能力：
- **挑选**：批量扫描目录，缩略图网格/胶片条展示，清晰度 + 美学双评分，糊片标记，AI 选片排序，AI 标签搜索。
- **修图**：Lightroom 风格的分组参数面板（白平衡 / 基本 / 色彩 / 曲线 / 细节 / 人像 / AI 增强 / 几何裁切），实时预览，撤销重做，预设一键套用。
- **导出**：批量渲染到 `_enhanced/` 子目录，或按参数生成冲印清单。
- **AI**：单张建议、批量选片、自然语言指令修图、批量修图、自动打标签，全部可在后台线程运行、可中途停止。

---

## 2. 启动与环境

### 2.1 启动
```
# 工作目录为项目根
pythonw -m photo_tool.gui          # 后台无控制台启动（生产）
python -m photo_tool.gui           # 带控制台（调试，可看异常）
```
项目根的 `启动照片工具.bat` 即调用 `pythonw -m photo_tool.gui`。

### 2.2 运行依赖（桌面端）
- Python 3.14（系统安装，`C:\Users\wangz\AppData\Local\Programs\Python\Python314`）
- `PyQt6`、`numpy`、`Pillow`、`opencv-python`、`rawpy`（解码 RAW NEF/NEF 压缩）
- AI 接口仅用标准库，无需额外包

### 2.3 AI 首次配置
点击工具栏 **⚙** 打开 AI 设置，填入 DeepSeek 兼容接口的 **Base URL** 与 **API Key**（Key 输入框为密码回显，可点右侧眼睛切换显示），点「测试连接」验证后保存。Key 存于本机 `QSettings("Z30", "PhotoTool")`。

---

## 3. 界面分区总览

主窗口 `QMainWindow` 中央部件为纵向 `QVBoxLayout`，自上而下五个区：

```
┌─────────────────────────────────────────────────────────────┐
│  顶部工具栏（两行：导入/修图/AI ；排序/筛选/历史/导出等）        │  TopBar
├──────────┬──────────────────────────────────┬───────────────┤
│ 左侧预设  │        中间画布（预览 + 直方图）    │  右侧参数面板   │
│  面板     │                                  │  （分组滑块）    │
├──────────┴──────────────────────────────────┴───────────────┤
│  底部胶片条（拍立得卡片列表，可拖拽排序 / 删除 / 多选）          │  Filmstrip
└─────────────────────────────────────────────────────────────┘
```

- 左侧预设面板固定宽 **210px**，右侧参数面板固定宽 **270px**，中间画布可伸缩。
- 窗口默认 1500×900，最小 1080×640。

---

## 4. 顶部工具栏（TopBar）

工具栏在 `_build_toolbar()` 中构建，分两行。按钮分三档样式：
- `PrimaryBtn`：琥珀色实底（主操作）
- `HeroBtn`：琥珀→砖红渐变（强调 / 新功能）
- 默认 `ToolBtn`：灰底，hover 变琥珀描边
- 工具栏所有按钮均 `setFocusPolicy(NoFocus)`，避免抢键盘焦点。

### 4.1 第一行：导入 / 修图 / AI

| 控件 | 文本 | 样式 | 槽函数 | 说明 |
|------|------|------|--------|------|
| `open_btn` | `导入 ▾` | ToolBtn | `_show_import_menu` | **带下拉菜单的导入入口**（见下表菜单）。快捷键 Ctrl+O / Ctrl+I 也由菜单触发 |
| 分隔线 `ToolSep` | — | — | — | 1px 竖线 |
| `auto_btn` | `⚡ 一键修图` | PrimaryBtn | `_auto_develop` | 本地算法自动出曝光/白平衡/色彩/细节参数（快捷键 A）。无网络也能用 |
| `ai_menu_btn` | `✨ AI 功能 ▾` | HeroBtn | `_show_ai_menu` | **5 个 AI 功能收进此菜单**（见下表），运行中菜单项会显示「分析中…」 |

**导入菜单**（`open_btn.menu()`，`_build_import_menu`）：

| 菜单项 | 文本 | 快捷键 | 槽函数 | 说明 |
|--------|------|--------|--------|------|
| 打开文件夹 | `📁 打开文件夹…   (Ctrl+O)` | Ctrl+O | `_choose_folder` | 选目录，递归扫描所有支持的照片，**清空当前列表重建**并按综合分排序 |
| 分隔线 | — | — | — | — |
| 导入文件 | `🖼 导入文件…   (Ctrl+I)` | Ctrl+I | `_choose_files` | `QFileDialog.getOpenFileNames` 多选，**追加到当前列表**（不清空、不打乱原顺序），已存在的自动去重。支持继续导入：可反复调用不断累加 |

> 说明：导入文件夹 vs 导入文件的差异由 `load_files(files, append=...)` 的 `append` 参数控制。`append=False` 清空 `items/grid/adjusts/history` 并触发 `_sort_by_score()`；`append=True` 仅追加新文件，`index` 从 `max(items.keys())+1` 延续，完成后不自动排序。追加导入的缩略图由 `ScanWorker(start_index=...)` 带偏移回传。

**AI 功能菜单**（`ai_menu_btn.menu()`，`_build_ai_menu`）：

| 菜单项 | 文本 | 对应属性 | 槽函数 | 说明 |
|--------|------|----------|--------|------|
| AI 建议 | `✨ AI 建议` | `ai_btn` (QAction) | `_ai_suggest` | 分析当前照片，弹出对话框给建议，确认后应用 |
| AI 选片 | `🎯 AI 选片` | `rank_btn` (QAction) | `_ai_rank` | 批量打分排序，重排胶片条并加「AI #N」角标，结束弹结果统计 |
| 指令修图 | `💬 指令修图` | `cmd_btn` (QAction) | `_ai_command` | 输入自然语言指令（如「压暗高光、暖一点」），解析为参数。若有多选则批量应用 |
| 批量修图 | `🖨 批量修图` | `batch_btn` (QAction) | `_ai_batch` | 对选中/全部照片逐张自动出 AI 建议并应用（无指令，AI 自主判断），边出边应用 |
| AI 标签 | `🏷 AI 标签` | `tag_btn` (QAction) | `_ai_tag` | 批量识别内容打标签，卡片左下角显示标签，可用搜索框过滤 |

> 注意：`ai_btn/rank_btn/cmd_btn/batch_btn/tag_btn` 的属性名沿用历史，但类型已从 `QPushButton` 改为 `QAction`（挂在菜单里）。其它代码里对它们的 `setEnabled()/setText()` 调用无需改动，因为 `QAction` 同样支持这两个方法。运行中对应菜单项会被 `setEnabled(False)` 防重复触发，并 `setText("… 分析中")` 提示进度。

### 4.2 第二行：排序 / 筛选 / 历史 / 导出

| 控件 | 类型 / 文本 | 槽函数 | 说明 |
|------|------------|--------|------|
| `sort_label` | 文本 `排序` | — | 标签 |
| `sort_combo` | QComboBox：`综合分 / 清晰度 / 美学 / AI 推荐` | `_on_sort_changed` | 切换胶片条排序。选「AI 推荐」时若未跑过 AI 选片会提示先运行 |
| `blurry_only` | QCheckBox `仅看糊片` | `_apply_filter` | 勾选后胶片条只显示清晰度判糊的照片（`_on_thumb_ready` 回传的 `blurry=True`） |
| `tag_search` | QLineEdit 占位 `🔍 搜标签…` | `_on_tag_search` | 按 AI 标签过滤胶片条（子串匹配，不分大小写）。清空即恢复全部 |
| `undo_btn` | `↶` 宽 32 | `_undo` | 撤销上一步参数调整（快捷键 Ctrl+Z） |
| `redo_btn` | `↷` 宽 32 | `_redo` | 重做（快捷键 Ctrl+Shift+Z 或 Ctrl+Y） |
| `reset_btn` | `复位` 宽 44 | `_reset_adjust` | 复位当前照片的色调参数为默认（快捷键 Ctrl+R） |
| `settings_btn` | `⚙` 宽 32 | `_open_settings` | 打开 AI 设置对话框（Base URL / API Key / 测试连接） |
| 分隔线 | — | — | — |
| `compare_btn` | `分屏对比` **可勾选** | `_toggle_compare` | 勾选后画布分屏：左修图后 / 右原片（带分割线）。等价于按住 `\` 但为持续模式 |
| `export_btn` | `导出` | `_start_export` | 批量渲染导出到 `<输入目录>/_enhanced/`。无照片时禁用 |
| `develop_btn` | `自动冲印` | `_open_develop` | 打开冲印对话框，按每张参数生成冲印清单 |
| `purge_btn` | `清理废片` | `_purge_marked` | 把所有标记为废片的照片移入 `<输入目录>/_rejected/`（不直接删磁盘，可恢复）。无选中时按 Delete 也触发此功能 |

---

## 5. 左侧预设面板

固定宽 210px，`_build_left_panel()` 构建。用于套用冲印/胶片风格预设。

| 控件 | 文本 / 类型 | 槽函数 | 说明 |
|------|------------|--------|------|
| `original_btn` | `原片`（MiniBtn） | 内联：`style_list.setCurrentRow(0)` | 一键复位到原片（即列表第 0 项「原片」） |
| `style_list` | QListWidget（IconMode + 分组） | `_on_style_changed` | 列表第 0 项为「原片」，其余按 `StyleRegistry` 的胶片模拟分组（如经典负片/电影/街拍等）展示风格卡片。点选即套用到当前照片，并记录到撤销历史 |
| `strength_row` | 滑块 `强度` 0–100，默认 100 | `_on_strength_changed` | 控制预设强度。100=完全套用，往 0 衰减为原片。实时预览 |
| `sync_btn` | `参数同步到全部`（MiniBtn） | `_apply_adjust_all` | 把当前照片的色调参数复制到列表中**所有**照片（批量统一风格）。会推送撤销历史 |
| 提示文字 | `（参数会记录到撤销历史 ↶）` | — | 静态说明 |

> 预设的「胶片模拟」风格来自 `src/photo_tool/styles.py` 的 `StyleRegistry`，从项目根 `styles/` 目录加载 JSON。新增风格只需在 `styles/` 下放 JSON 并注册，面板自动出现。

---

## 6. 中间画布区

`_build_center()` 构建，三层叠加：预览图层（底）+ 直方图（右上）+ 渲染进度浮层（底部居中）。

### 6.1 预览画布 `ZoomImageLabel`（`widgets.py`）
| 交互 | 行为 |
|------|------|
| 滚轮 | 以鼠标位置为锚点缩放（缩放锚点修复版） |
| 拖拽（非裁切模式） | 平移画面 |
| 拖拽（裁切模式） | 框选矩形选区 → 发出 `crop_selected` 信号 → 应用裁切 |
| 按住 `\` | 临时分屏显示原片（松手恢复），由 `keyPressEvent/keyReleaseEvent` 驱动 |
| 双击滑块 | 归零（SliderRow 行为） |

画布发出的信号：
- `zoom_changed(float)` → `_on_zoom_changed` 更新缩放徽章
- `crop_selected(QRect)` → `_on_crop_selected` 把选区写入 `adjusts[idx].crop` 并重渲染

### 6.2 浮层与控件
| 控件 | 说明 |
|------|------|
| `scene_badge` | 画布左上角，显示一键修图识别的场景名 + 识别到的标签（半透明徽章） |
| `histogram` | 右上角 `HistogramView`，随当前照片实时刷新亮度直方图 |
| `render_overlay` | 画布底部居中，渲染耗时 >0.5s 时显示「渲染中… N%」进度，含看门狗（卡住 15s 自动收起） |

### 6.3 缩放栏（画布下方居中）
| 控件 | 文本 | 槽函数 | 说明 |
|------|------|--------|------|
| `zoom_badge` | — | — | 显示当前缩放百分比（如 `100%`） |
| `render_badge` | — | — | 显示渲染耗时/缓存状态（如 `草稿 120ms`），收到 `stats` 信号更新 |
| `fit_btn` | `适应` | `preview_image.set_fit()` | 缩放至适应窗口（快捷键 0） |
| `one_btn` | `1:1` | `preview_image.zoom_100()` | 缩放到 100% 实际像素（快捷键 1） |
| `hint` | `（滚轮缩放 · 拖拽平移 · 按住 \ 看原片）` | — | 静态提示 |

### 6.4 信息栏（画布最下方）
| 控件 | 说明 |
|------|------|
| `preview_title` | 大字号显示当前文件名 |
| `preview_meta` | 显示 EXIF：相机 / 镜头 / 焦距 / 光圈 / 快门 / ISO（解码后填充） |

---

## 7. 右侧参数面板

固定宽 270px，`_build_right_panel()` 构建，放入可滚动容器。从上到下：

### 7.1 一键修图卡（常驻顶部）
| 控件 | 文本 | 槽函数 | 说明 |
|------|------|--------|------|
| `auto_hero` | `⚡ 一键修图`（HeroBtn，高 40） | `_auto_develop` | 大按钮，与工具栏 `auto_btn` 等价，方便右手操作。本地算法，无需联网 |
| `scene_label` | — | — | 显示识别到的场景说明（如「逆光人像，压高光提主体」） |

### 7.2 画面评估卡
| 控件 | 说明 |
|------|------|
| `aesthetic_label` | 显示美学评分（AI 评估返回，无则不显示） |
| `preview_issues` | 显示检测到的问题提示（如「高光溢出」「欠曝」），无问题为空 |

### 7.3 分组参数（Section，可折叠，每组有 ↺ 复位）

每个分组由 `panel.Section` 构建：标题栏点击 `head_btn` 折叠/展开，标题栏右侧 `reset_btn`（`↺`）复位本组所有参数为默认（`_on_section_reset(key)`）。参数行是 `SliderRow`：拖动实时预览（节流 60ms），松手写历史；**双击滑块归零**。

| 分组 | 默认 | 参数（key：中文名 / 范围 / 默认 / 显示） |
|------|------|--------------------------------------|
| **白平衡** | 展开 | `temp` 色温 / -100~100 / 0；`tint` 色调 / -100~100 / 0 |
| **基本** | 展开 | `exposure` 曝光 / -300~300 / 0（显示 `+1.5` 格式，值/100，单位 eV）；`contrast` 对比 / -100~100 / 0；`highlights` 高光 / -100~100 / 0；`shadows` 阴影 / -100~100 / 0；`whites` 白色 / -100~100 / 0；`blacks` 黑色 / -100~100 / 0 |
| **色彩** | 折叠 | `vibrance` 自然饱和 / -100~100 / 0；`saturation` 饱和 / -100~100 / 0；`skin_protect` 肤色保护 / 0~100 / 0 |
| **曲线** | 折叠 | `CurveEditor`：7 控制点曲线（端点固定），拖动控制点实时调色，**双击任一控制点复位该点**。对应 `adjusts.curve` 列表 |
| **细节** | 折叠 | `dehaze` 除雾 / -100~100 / 0；`clarity` 清晰度 / 0~100 / 0；`sharpen` 锐化 / 0~100 / 0；`denoise_luma` 亮度降噪 / 0~100 / 0；`denoise_chroma` 色噪降噪 / 0~100 / 0 |
| **人像美化** | 折叠 | `whiten` 美白 / 0~100 / 0；`smooth_skin` 柔肤 / 0~100 / 0 |
| **AI 增强** | 折叠 | `ai_lowlight` 低光增强 / 0~100 / 0；`local_boost` 局部曝光 / -100~100 / 0；`subject_pop` 主体突出 / -100~100 / 0 |
| **几何 / 裁切** | 折叠 | `rot` 旋转 / -1500~1500 / 0（显示 `-1.5°`~`+1.5°`，值/100）；`level_btn` 自动水平；`crop_btn` 框选裁切（可勾选，进入裁切模式）；`crop_clear_btn` 清除裁切；`crop_combo` 比例下拉：`不裁切 / 1:1 / 4:3 / 3:4 / 16:9 / 3:2 / 2:3` |

> 几何分组参数（旋转/裁切）**不进入撤销历史**（撤销只记录色调参数），这是设计约定。预设强度 `strength` 也独立。

### 7.4 底部操作
| 控件 | 文本 | 槽函数 | 说明 |
|------|------|--------|------|
| `mark_btn` | `标记为废片（空格）`（MiniBtn） | `_toggle_mark` | 标记/取消当前照片为废片。被标记的照片卡片显示「废」角标，可被「清理废片」批量移入 `_rejected/` |

---

## 8. 底部胶片条（Filmstrip）

`_build_filmstrip()` 构建，`widgets.FilmstripView` 实现，横向滚动的拍立得风格卡片列表。

### 8.1 单张卡片（`ThumbnailCard`）的视觉元素
| 元素 | 位置 | 说明 |
|------|------|------|
| 缩略图 | 居中 | 拍立得相纸样式（白底，底部白边略宽），由 `ScanWorker` 解码填充 |
| 文件名 | 底部左 | `name_label` |
| 分数徽章 | 底部右 | `score_label`：显示「清晰·美学」双分（如 `82·90`），悬浮提示给综合分。颜色分三档：`ok`（≥70 绿）/ `warn`（<70 橙）/ `blurry`（糊片红） |
| 废片角标 | 底部右（分数左侧） | `mark_label` 显示「废」，仅标记后可见 |
| AI 排名角标 | 左上 | `rank_label` 显示 `AI #N`，悬浮提示给 AI 选片理由（`set_ai_rank`） |
| 标签角标 | 左下 | `tag_label` 显示前两个 `#标签`，悬浮提示给全部标签 + 说明（`set_tags`） |
| 糊片高亮 | 整卡 | `blurry` 属性为 true 时卡片加红框（QSS） |
| 选中高亮 | 整卡 | `selected` 属性为 true 时琥珀描边 |

### 8.2 交互
| 操作 | 行为 |
|------|------|
| 单击 | 选中该张（`_on_card_clicked`）。支持 **Ctrl 多选**、**Shift 连选**（`selection_changed` → `_on_selection_changed`） |
| 双击 | 卡片发出 `double_clicked` 信号，但**主窗口当前未绑定**（预留扩展点，可接放大预览） |
| 拖拽排序 | 按住卡片拖动到目标位置，出现**琥珀色插入指示线**，松手重排（`_move_to`）。改的是 `grid._order` 显示顺序，不影响 `items` 字典。发出 `order_changed` |
| 右键菜单 | 弹出：`← 左移` / `→ 右移`（`move_card` 单步移动）/ `✕ 从列表移除（N 张）`（`remove_requested` → `_remove_indices`，**不删磁盘文件**，仅从列表移除） |
| 滚轮（无修饰键） | 翻片：向下→下一张，向上→上一张（`navigate_requested` → `_navigate`） |
| Shift+滚轮 | 横向滚动胶片条（交给滚动条） |

### 8.3 排序与筛选的联动
- `sort_combo` 切换 → `_sort_by_score()` 重排 `_order`（综合分 = 清晰 60% + 美学 40%）
- `blurry_only` / `tag_search` → `_apply_filter()` 控制卡片可见性（`setVisible`），不删除数据
- 追加导入（`append=True`）后**不**自动排序，新照片接在末尾；手动切排序下拉可重排

---

## 9. 快捷键总表

| 快捷键 | 功能 | 实现 |
|--------|------|------|
| `←` / `→` | 上一张 / 下一张 | `_navigate(-1/1)` |
| `空格` | 标记/取消废片 | `_toggle_mark` |
| `Delete` | 有选中→从列表移除选中；无选中→清理废片 | `_on_delete_key` |
| `Ctrl+Z` | 撤销 | `_undo` |
| `Ctrl+Shift+Z` 或 `Ctrl+Y` | 重做 | `_redo` |
| `Ctrl+R` | 复位当前照片色调参数 | `_reset_adjust` |
| `Ctrl+O` | 打开文件夹 | `_choose_folder` |
| `Ctrl+I` | 导入文件（追加） | `_choose_files` |
| `A` | 一键修图 | `_auto_develop` |
| `Ctrl+E` | 导出 | `_start_export` |
| `0` | 缩放适应窗口 | `preview_image.set_fit()` |
| `1` | 缩放到 1:1 | `preview_image.zoom_100()` |
| 按住 `\` | 临时看原片（松开恢复） | `keyPressEvent`/`keyReleaseEvent` → `set_compare` |
| 双击滑块 | 该参数归零 | `SliderRow` 内置 |
| 双击曲线控制点 | 该点复位 | `CurveEditor` 内置 |

---

## 10. AI 功能详解

所有 AI 功能共用：入口先调 `_ai_key_present()` 校验 Key（未配置则弹提示引导去设置）；调用链走 `workers.py` 里的 `QThread` worker，结果通过信号回主线程；**桌面端没有独立的「停止 AI」按钮**，运行中切换/导入照片或关闭窗口会触发 `_stop_ai_workers()` 中断（置各 worker 的停止标志）。

### 10.1 ✨ AI 建议（`_ai_suggest` → `AISuggestWorker`）
1. 校验当前照片与 Key；取当前照片 JPEG 字节（`to_jpeg_bytes`）。
2. 启动 `AISuggestWorker`，`ai_btn` 置「分析中…」并禁用。
3. Worker 返回 `{reason, params, film, score}`。
4. 弹出 `AiSuggestDialog`：
   - 顶部 `💡` 显示 AI 理由（reason）
   - 列表显示「建议调整」参数（用 `FIELD_LABELS` 转中文，如「曝光：+1.2」）
   - 若有 `film` 字段，显示「🎞 推荐套用胶片风格：xxx」
   - 按钮：`取消`（不应用）/ `应用建议`（PrimaryBtn，确认）
5. 确认后 `_apply_ai_params`：推送撤销历史 → `AdjustParams.from_dict(params)` → 同步面板 → 重渲染 → 若推荐了胶片风格则自动选中对应预设行。

### 10.2 🎯 AI 选片（`_ai_rank` → `AIRankWorker`）
1. 收集当前可见照片（受筛选影响），批量送 AI 评分排序。
2. 每张回来即 `card.set_ai_rank(rank, reason)`，卡片左上角出现 `AI #N` 角标（悬停看理由）。
3. 全部完成后：按 AI 排名重排胶片条 `_order`；弹出 `AiRankResultDialog` 列出 `#排名 文件名 —— 理由`，按钮 `好的` 关闭。
4. 此时 `sort_combo` 切到「AI 推荐」即按此顺序显示。

### 10.3 💬 指令修图（`_ai_command` → `AICommandDialog`）
1. 弹出 `AICommandDialog`：
   - 多行输入框（`QPlainTextEdit`），占位提示示例：「调暖一点，压高光，加一点饱和 / 转黑白 / 提亮暗部，降低对比」
   - 复选框 `对选中 / 全部照片批量执行此指令`
   - 按钮：`取消` / `执行`（空指令会提示先输入）
2. 未勾选批量 → 仅对当前照片跑 `AICommandWorker`，返回参数直接应用（不弹确认，直接生效）。
3. 勾选批量 → 跑 `AIBatchWorker`（带该指令），逐张解析并应用，边出边更新。

### 10.4 🖨 批量修图（`_ai_batch` → `AIBatchWorker`）
1. 确认对话框后启动（指令为空，AI 对每张自主判断出建议）。
2. 逐张返回参数 → 应用到对应照片 → 收集理由摘要。
3. 运行中 `batch_btn`/`cmd_btn` 状态联动禁用防重入。

### 10.5 🏷 AI 标签（`_ai_tag` → `AITagWorker`）
1. 批量送 AI 识别内容，返回 `{tags, caption}`。
2. 每张 `card.set_tags(tags, caption)`：卡片左下角显示前两个 `#标签`，悬停看全部标签 + 说明。
3. 完成后顶部 `tag_search` 即可按标签过滤。

### 10.6 ⚙ AI 设置（`_open_settings` → `AISettingsDialog`）
| 控件 | 说明 |
|------|------|
| 提示文字 | 「填入 DeepSeek API Key… Key 只保存在本机」 |
| `key_edit` | API Key 输入框，`Password` 回显，占位 `sk-...` |
| `show_cb` | `显示 Key` 复选框，切换明文/密文 |
| `test_btn` | `测试连接` → 启动 `_PingWorker` 后台验证，成功弹「连接成功，Key 可用」，失败弹错误详情；运行中按钮显示「测试中…」并禁用 |
| `url_edit` | Base URL（一般无需修改） |
| `取消` / `保存` | 保存写入 `QSettings`（`ai_settings.set_api_key/set_base_url`）并关闭 |

---

## 11. 后台线程（workers.py）

| Worker | 触发 | 关键信号 | 作用 |
|--------|------|----------|------|
| `ScanWorker` | 导入文件夹/文件 | `thumbnail_ready(index, qimage, score, blurry, meta)`、`progress(done,total)`、`finished_all(done)` | 多进程（进程池 + 串行补齐）解码缩略图、算清晰度、判糊、读 EXIF。支持 `start_index` 偏移（追加导入用）和 `stop()` |
| `PreviewWorker` | 常驻（启动即开） | `draft_ready`、`preview_ready`、`stats`、`render_progress` | 渲染当前照片（草稿 1000px 快速预览 + 终稿 1700px），带缓存。`stop()` 在关窗时调用 |
| `AutoAdjustWorker` | 一键修图 | `done(params)` | 本地算法自动出参数，无网络 |
| `AISuggestWorker` | AI 建议 | `done(result)` | 单张 AI 分析，返回 params/reason/film |
| `AIRankWorker` | AI 选片 | `progress(index, rank, reason)`、`done(stats)` | 批量排序 |
| `AICommandWorker` | 指令修图（单张） | `done(params)` | 单张指令解析 |
| `AIBatchWorker` | 批量修图 / 指令批量 | `progress(index, params, reason)`、`done(reasons)` | 逐张应用 |
| `AITagWorker` | AI 标签 | `progress(index, tags, caption)`、`done(count)` | 批量打标 |
| `ExportWorker` | 导出 | `progress(done,total)`、`done(count, path, errors)` | 批量渲染导出到 `_enhanced/` |
| `_PingWorker` | AI 设置测试连接 | `done(ok, msg)` | 验证 Key/URL（在 ai_dialog.py 内） |

> **渲染调度机制**：改参数不直接渲染，而是 `_schedule_preview()` 启动两个单 shot 定时器——`_preview_timer`（默认 ~100ms，出草稿）和 `_final_timer`（~280ms，出终稿）。用 `_state_gen`/`_final_shown` 世代号丢弃过期回调，避免旧参数覆盖新参数。渲染耗时 >0.5s 才显示浮层（`_overlay_show_timer`），并有 15s 看门狗防卡死。

---

## 12. 数据结构与关键状态

| 属性 | 类型 | 说明 |
|------|------|------|
| `items` | `dict[int, dict]` | index → `{path, score, blurry, issues, meta}`。index 在追加导入时延续不连续 |
| `adjusts` | `dict[int, AdjustParams]` | 每张照片的修图参数（`from adjust.py`，有 `from_dict`） |
| `marked` | `set[int]` | 标记为废片的 index |
| `files` | `list[Path]` | 当前文件列表（重建时从 items 派生） |
| `current_index` | `int | None` | 当前预览的照片 |
| `input_dir` | `Path | None` | 输入目录，决定导出/废片去向 |
| `_history` / `_redo_stack` | `list[tuple[int, AdjustParams]]` | 撤销/重做栈，仅记录**色调参数**（几何/预设独立） |
| `grid._order` | `list[int]` | 胶片条显示顺序（拖拽排序改它，不影响 items） |
| `_ai_style_map` | `dict[str,str]` | AI 推荐风格名 → 预设行名的映射 |

**目录约定**：
- 导出：`<input_dir>/_enhanced/`（跳过已存在，不覆盖）
- 废片：`<input_dir>/_rejected/`（移入而非删除，可恢复）
- 扫描时自动跳过 `_rejected`、`_enhanced`、隐藏目录

---

## 13. 典型操作流程

**挑选流程**：导入 ▾ → 打开文件夹 → 等扫描完（按综合分自动排序）→ 看分数徽章/糊片红框挑片 → 空格标废片 → 🎯 AI 选片 让 AI 重排 → 🏷 AI 标签 后用搜索框过滤 → 选出的好片继续修图，废片用「清理废片」归到 `_rejected/`。

**单张修图**：选中照片 → ⚡ 一键修图 打底 → 右侧面板微调（白平衡/基本/曲线/细节）→ 套左侧预设 + 调强度 → 按住 `\` 对比原片 → 满意后下一张。

**批量风格**：调好一张 → 左侧「参数同步到全部」→ Ctrl+E 导出到 `_enhanced/`。

**继续导入**：已打开一个文件夹后，再点 导入 ▾ → 导入文件（Ctrl+I）选其它照片 → 追加到列表末尾，可反复累加；切排序下拉可统一重排。

---

## 14. 移交开发须知

### 14.1 模块文件清单
| 文件 | 职责 |
|------|------|
| `gui/main_window.py` | 主窗口：工具栏/面板/胶片条组装、所有槽函数、状态机 |
| `gui/widgets.py` | `ZoomImageLabel`（画布）、`ThumbnailCard`（卡片）、`FilmstripView`（胶片条，含拖拽/右键）、`HistogramView` |
| `gui/panel.py` | `SliderRow`（带复位的参数行）、`Section`（可折叠分组）、`CurveEditor`（7 点曲线） |
| `gui/workers.py` | 所有 `QThread` 后台 worker + `fast_decode` 解码 |
| `gui/ai_dialog.py` | AI 各对话框 + `AISettingsDialog` + `_PingWorker` |
| `gui/theme.py` | 配色常量 + 全部 QSS。**改色只改这里的常量** |
| `ai/deepseek.py` | AI 接口（标准库 urllib）、`FIELD_LABELS`、`ping`、容错 JSON 解析 |
| `ai/settings.py` | Key/Base URL 的 QSettings 读写 |
| `adjust.py` | `AdjustParams` 数据类 + `from_dict` |
| `styles.py` | 胶片风格注册表 `StyleRegistry` |
| `decoder.py` | RAW/JPG 解码、`SUPPORTED_EXT`、清晰度/糊片判定 |

### 14.2 扩展点
- **加工具栏按钮**：在 `_build_toolbar` 用 `self._tool_btn("文本", "提示", self._handler, obj="PrimaryBtn"/"HeroBtn")`，行布局 `addWidget`。样式档：默认 / `PrimaryBtn` / `HeroBtn`。
- **加 AI 菜单项**：在 `_build_ai_menu` 用 `self._menu_action(menu, "文本", "提示", self._handler)` 追加，属性名建议沿用，worker 放 `workers.py`。
- **加参数滑块**：在 `main_window.py` 顶部 SPECS 加规格（min/max/default/显示函数），在 `_build_right_panel` 的对应 Section 加 `self._add_row(key)`，`AdjustParams` 需有对应字段。
- **加预设风格**：在 `styles/` 放 JSON 并在 `styles.py` 注册，左侧面板自动出现。
- **接 AI 到其它模型**：只改 `ai/deepseek.py`（provider 适配层），UI 层不动；保持 `urllib` 直连、不新增第三方依赖。
- **胶片条卡片双击**：`ThumbnailCard.double_clicked` 信号已预留，主窗口 `_build_filmstrip` 里 `.connect` 即可启用放大预览等。

### 14.3 开发约定
- 配色：复古感来自低饱和暖炭灰背景 + 琥珀金/砖红点缀，**不要用过饱和背景**（干扰判白平衡）。功能性色（RGB 曲线红绿蓝、网格白线、死黑/死白裁切指示）勿动。
- 后台任务一律走 `QThread` worker + 信号回传，**绝不阻塞 UI**。
- 外部 API 返回值要容错：JSON 失败 → 剥 markdown 围栏 → 取首尾大括号 → 仍失败抛错；参数限幅、剔除 0/未知字段/非数字。
- 几何参数（旋转/裁切）与预设强度不进撤销历史；色调参数才进。
- PowerShell 5 不支持 `&&`/`||`，脚本用 `;` + `$LASTEXITCODE` 判断；但当前 Shell 是 Git Bash，可用 `&&`。
- 验证顺序：`py_compile` 语法 → 纯逻辑离线测 → `QT_QPA_PLATFORM=offscreen` 离屏截图看渲染 → 重启 GUI 实测。

