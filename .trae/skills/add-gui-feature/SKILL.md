---
name: add-gui-feature
description: 在 Z30 修图工作台（PyQt6）中接入新 GUI 功能的标准流程。用户要加按钮、面板、滑块、后台任务、外部 API 或新能力时使用。不要用于与本项目无关的通用 PyQt 代码。
---

# 新增 GUI 功能接入流程

本技能是本仓库的接入约定。先摸底再动手，改任何文件前必须 Read 最新内容（历史读取会被清除，`old_string` 必须精确匹配）。

## 1. 先摸清接入点

用搜索子代理或 Grep 搞清插入位置，关键文件：

| 文件 | 作用 |
|------|------|
| `src/photo_tool/gui/theme.py` | 配色常量 + QSS。改色只改这里的常量，别散落硬编码 |
| `src/photo_tool/gui/widgets.py` | 自定义绘制控件（预览图、缩略图卡、胶片条） |
| `src/photo_tool/gui/panel.py` | 滑块 / 直方图 / 曲线面板 |
| `src/photo_tool/gui/workers.py` | 后台 worker（`QThread`，信号回传）+ `fast_decode(path, max_size)` |
| `src/photo_tool/gui/main_window.py` | 主窗口；工具栏在 `_build_toolbar`，参数应用走 `_sync_adjust_panel()` + `_schedule_preview()` |
| `src/photo_tool/adjust.py` | `AdjustParams` 数据类，有 `from_dict(dict)` 可把字典映射回参数 |
| `src/photo_tool/styles.py` | 胶片风格注册表，`registry.list(kinds=("film",))` 取风格列表 |

## 2. 新增能力的分层

- 纯逻辑 / 算法 → `src/photo_tool/` 下新建模块（如 `ai/`、`enhancer.py`）。
- 外部 API → 建 **provider 适配层**（统一接口，以后换模型只加一个类），用**标准库 `urllib` 直连，不新增第三方依赖**。
- 配置 / 密钥 → 收口到单一 settings 模块，用 `QSettings("Z30", "PhotoTool")` 存本机；Key 输入框用 `Password` 回显 + 显示开关。
- 后台任务 → 在 `workers.py` 加 `QThread` worker，`finished` / `failed` 信号回传，**绝不阻塞 UI**。
- UI 入口 → `main_window.py` 挂按钮，启动 worker 并接信号。

## 3. 应用参数到当前照片（复用现成流程）

和 `_on_auto_done` 一致的标准写法：

```python
self._push_history()                      # 可撤销
self.adjusts[idx] = AdjustParams.from_dict(params)
self._sync_adjust_panel()                 # 滑块同步到 UI
self._schedule_preview(delay_draft=0)     # 触发重渲染
```

要套用 AI 推荐的胶片风格时：

```python
row = self._find_style_row(name)
if row >= 0 and self.style_list.currentRow() != row:
    self._syncing = True                  # 守卫，避免递归
    self.style_list.setCurrentRow(row)
    self._syncing = False
```

## 4. 工具栏加按钮

在 `_build_toolbar` 里：

```python
self.xxx_btn = self._tool_btn("✨ 功能名", "提示说明", self._handler, obj="HeroBtn")
h.addWidget(self.xxx_btn)
```

- 普通按钮：默认样式；主操作 `obj="PrimaryBtn"`；强调新功能 `obj="HeroBtn"`（琥珀→砖红渐变）。
- 小图标按钮：`.setFixedWidth(32)`。

## 5. 验证（按顺序）

1. 编译：`python -m py_compile <改动文件>`。PowerShell 用 `;` 和 `if ($LASTEXITCODE -eq 0)` 判断，**不能用 `&&`/`||`**。
2. 纯逻辑先离线测（如 JSON 解析 / 参数清洗）：写脚本到 `%TEMP%` 跑，别花真实 API 调用。
3. 离屏截图看渲染：设 `QT_QPA_PLATFORM=offscreen`，构造窗口 `.grab()` 存 PNG（需 `dangerouslyDisableSandbox: true`）。脚本放 `%TEMP%`，不放工作区。
4. 重启 GUI：杀旧进程 → `Start-Process pythonw -ArgumentList '-m','photo_tool.gui'` → 确认 PID 存活后报告给用户。

## 6. 已踩过的坑

- **PyQt6 重载崩溃**：`QRadialGradient(QPoint, ...)` 传整数 `QPoint` 会直接崩溃（退出码 -1073740791，无 Python 报错），必须传 `QPointF`；`QLinearGradient(x1,y1,x2,y2)` 用数值坐标则没问题。
- PowerShell 5 不支持 `&&`/`||`；建目录用 `New-Item -ItemType Directory -Force`，**别用 `mkdir -p`**。
- 配色不能用过饱和背景（会干扰用户判白平衡）：复古感来自低饱和暖炭灰背景 + 琥珀金 / 砖红点缀色，见 `theme.py` 顶部常量。
- 功能性色彩别动：RGB 曲线的红 / 绿 / 蓝、网格白线、死黑 / 死白裁切指示色。
- 外部 API 返回值要做容错：JSON 解析失败 → 剥 markdown 围栏 → 取首尾大括号片段 → 仍失败抛错；参数要限幅、剔除 0 / 未知字段 / 非数字。
