# AI 换图流水线（一次生成版）

把「衣服图 + 模特图 + 人脸图」一次生成：换脸、换衣、保留背景，一次图片调用完成，再按 8 项质检，合格后写入 `货号/AI成品/`，不合格进局域网审核台人工处理。

> 旧的两段式（先试衣、再换脸）已删除。旧任务已备份到 `run/archive/`，线上库已清空。

## 1. 素材目录

```text
根目录/项目A/
├── 人脸图/                       # 项目级，同一人 4-7 张不同角度
│   ├── 正面.jpg
│   ├── 左侧45.jpg
│   ├── 右侧45.jpg
│   ├── 左侧.jpg
│   └── 右侧.jpg
├── 上装/
│   └── 货号A/
│       ├── 衣服图/
│       │   ├── 整体/
│       │   │   ├── 正面.jpg
│       │   │   └── 背面.jpg
│       │   └── 细节/
│       │       ├── 领口/
│       │       ├── 袖口/
│       │       ├── 口袋/
│       │       ├── 拉链/
│       │       ├── 纽扣/
│       │       ├── 下摆/
│       │       ├── 图案/
│       │       └── 面料/
│       ├── 模特图/               # 放几张跑几张；不跑的放 备选/
│       └── AI成品/               # 程序自动创建
├── 下装/
│   └── 货号A/
│       ├── 衣服图/{整体,细节/角色}
│       ├── 模特图/
│       └── AI成品/
├── 套装/
│   └── 货号A/
│       ├── 衣服图/
│       │   ├── 上装/{整体,细节/角色}
│       │   └── 下装/{整体,细节/角色}
│       ├── 模特图/
│       └── AI成品/
└── ...
```

规则：
- `上装/货号A`、`下装/货号A`、`套装/货号A` 是三个独立任务组；同一货号出现在多个类型里就分别跑。
- `模特图/` 顶层每张图建一个任务；`模特图/备选/`、`模特图/已跑/` 子目录忽略。
- `衣服图/整体/` 里可放真人上身效果图，建议至少 1 张并裁掉头部；有头原图放 `整体/原图有头/`（不扫描）。
- 项目 `人脸图/` 放真实照片；AI 补充角度放 `人脸图/AI角度/`，扫描时排在真实照片之后。
- 人脸被手机/帽子/头发遮挡、背对镜头或只有下半身时，自动跳过换脸，只换衣服（上装/下装/套装通用）。
- 细节目录只认：`领口/袖口/口袋/拉链/纽扣/下摆/图案/面料`；未知目录告警并忽略。
- 文件名不限，按自然序；关键图用数字前缀靠前。
- 成品写在任务组自己的 `AI成品/`。

### 平铺目录 / 只换衣服模式

当前桌面素材使用 `运营/日期/货号/衣服图|模特图`，没有项目级 `人脸图/`，也不需要上装/下装分类目录。`config/config.json` 打开：

```json
{
  "layout": "flat",
  "clothing_only": true,
  "min_detail_images": 0,
  "min_clothing_images": 1
}
```

- `layout=flat`：递归查找所有 `衣服图`，任务类型记为 `单品`。
- `clothing_only=true`：跳过选脸和换脸，只把参考图里的那件衣服（上装或下装）换到模特身上；质检使用 7 项无脸标准。
- 衣服图可以放在 `衣服图/整体`、`衣服图/细节/<角色>`，也可以直接放 `衣服图` 根目录；根目录图片按整体图处理。
- 模特图放几张就生成几个任务；`模特图/备选` 等子目录不扫描。

### 自动开始的数量阈值

| 条件 | 默认 |
|---|---|
| `模特图/` 顶层图片 | ≥1 |
| `衣服图/整体/` | ≥1 |
| `衣服图/细节/` 合计 | ≥2（当前配置；建议 ≥4） |
| `衣服图/整体+细节` 合计 | ≥6（当前配置；建议 ≥7） |
| 项目 `人脸图/` | ≥4 |

- 达到阈值：扫描直接建任务，worker 自动开始。
- 不达标：只告警，不建任务（`clothing_too_few` / `detail_too_few` / `face_too_few` / `model_missing`）。

## 2. 环境与依赖

- macOS 12+ 或 Windows 10/11
- Python 3.13
- 无必需第三方依赖。图片缩放顺序：Pillow（可选）→ macOS `sips` → Windows PowerShell `System.Drawing`；宽高读取用纯 Python，优先不依赖外部命令。
- 不改 `.env` / `requirements.txt`

### Windows 安装

1. 安装 Python 3.13（python.org 安装包，勾选 Add Python to PATH），确认：
   ```bat
   py -3.13 --version
   ```
2. 复制配置并改素材根目录：
   ```bat
   copy config\config.example.json config\config.json
   notepad config\config.json
   ```
   `root` 建议用映射盘路径，例如 `Z:/AI换图测试`，避免 JSON 里写反斜杠转义。
3. 配置密钥文件 `%USERPROFILE%\.config\ai-image-pipeline\env`：
   ```text
   API88_KEY=你的密钥
   ```
4. 自检并启动：
   ```bat
   py -3.13 -m app doctor
   py -3.13 -m app scan
   .\scripts\run.ps1
   ```
   如果 PowerShell 提示禁止运行脚本，用：
   ```bat
   powershell -ExecutionPolicy Bypass -File .\scripts\run.ps1
   ```
   也可以直接双击/运行 `scripts\run.bat`。

Windows 默认用 PowerShell 缩放图片；不装 Pillow 也能跑。素材多、图片大时，可选安装 Pillow 提速：
```bat
py -3.13 -m pip install Pillow
```

## 3. 配置

`config/config.json` 关键项：

```json
{
  "root": "素材",
  "image_model": "gemini-3-pro-image",
  "image_resolution": "2K",
  "llm_model": "gemini-3.1-pro-preview",
  "generation_mode": "one_shot",
  "auto_publish": false,
  "max_rounds": 1,
  "max_one_shot_refs": 14,
  "max_writer_refs": 9,
  "max_qc_detail_images": 4,
  "min_model_images": 1,
  "min_whole_images": 1,
  "min_detail_images": 4,
  "min_clothing_images": 7,
  "min_face_images": 4
}
```

- `auto_publish=false`：质检通过也进待复核，人工确认后才发布（第一版为了准确率，默认关闭自动发布）。
- `local_export=true`：任务生成成功后立即把图写入本地；通过写 `AI成品/` 并生成 `成功对比图/`，失败或待定写 `AI成品/人工审核/` 并标注问题。
- 密钥只从环境变量 `API88_KEY` 读取，推荐放 `~/.config/ai-image-pipeline/env`。

## 4. 命令

```bash
cd ai-image-pipeline

# 初始化数据库
py -3.13 -m app init-db

# 环境自检
py -3.13 -m app doctor

# 只扫描（不产生费用），看任务配对和告警
py -3.13 -m app scan

# 手动跑 1 个任务
py -3.13 -m app once --limit 1

# 启动完整服务：扫描 + 出图 + 审核台
./scripts/run.sh

# 只启动审核台，不跑任务
py -3.13 -m app review

# 报告
py -3.13 -m app report

# 单任务
py -3.13 -m app task list
py -3.13 -m app task show 1
py -3.13 -m app task approve 1
py -3.13 -m app task retry 1 --from generate --note "领口要包边"
py -3.13 -m app task abandon 1
```

审核台地址启动后打印，token 在 `run/review_token.txt`。

## 5. 生成与质检流程

1. **扫描**：按上表数量阈值检查每个任务组；达标才建任务。
2. **服装分析**：视觉模型看衣服整体+细节（最多 9 张），输出版型/面料/长度/细节关键词。
3. **选脸**：先做一次文本视觉调用，判断模特图里的脸是否可见、是否适合高保真换脸，再从项目人脸图里选角度最接近的 1 张。脸被手机/帽子/头发大面积遮挡、后脑勺、背面或判断不适合换脸时，自动跳过换脸，只换衣服，不再进待复核。
4. **一次生成**：`模特底图 + 选中的 1 张人脸 + 服装整体/细节`，一次图片调用。参考图顺序：模特底图（图1） → 目标人脸（图2） → 服装整体 → 细节；14 张预算不够时丢细节，不丢底图和人脸。只带 1 张生成人脸是为了不让 4 张不同角度把人物“拉正”、改姿势；其余人脸仍用于质检。
5. **质检**：正常换脸 8 项（含 `face_identity`）；无脸模式 7 项，不要求露脸。并做比例硬校验（成品 vs 模特图标准画幅）。
6. **通过**：`auto_publish=true` 直接写 `货号/AI成品/`；默认 `false` 先进待复核，人工通过后发布。
7. **不合格**：当前测试配置 `max_rounds=1`，直接进待复核，不自动再生成；需要重试时在审核台手动点“重新生成”（会产生一次付费调用）。
8. **付费安全**：每次付费请求先写 `api_calls(prepared→sent)`；超时/断连/5xx/解析失败记为 `unknown`，任务转 `UNKNOWN_BILLING`，**绝不自动重发**。

## 6. 审核台

- 列表：待复核 / 计费不明 / 已发布 / 重做中。
- 详情：模特图、人脸图、衣服整体/细节（带角色标签）、成品、8 项质检、选脸结果、服装分析、参考图计划、API 台账。
- 操作：通过并发布、重新生成（1 次付费）、带备注重新生成、放弃。
- `auto_publish=false` 时，质检通过的任务也在待复核里，需要人工点“通过并发布”。

## 7. 用 mock API 零费用跑通

```bash
# 终端1：生成测试素材（新结构）
py -3.13 tests/fixtures/make_fixtures.py --root /tmp/aiimg_mock

# 终端2：启动假 API
py -3.13 scripts/mock_api.py --port 8899 --mode normal

# 终端3：临时配置 root 指向 /tmp/aiimg_mock、base_url 指向 127.0.0.1:8899
export API88_KEY=mock
py -3.13 -m app once --limit 1
```

mock 模式：`normal` / `fail500` / `empty` / `timeout` / `qcfail` / `promptfail`。

Windows 把临时目录换成 `%TEMP%\aiimg_mock`。

## 8. 测试

```bash
py -3.13 -m unittest discover -s tests -v
```

覆盖：角色目录扫描、上下装/套装任务组、数量阈值、任务键 v3、选脸与参考图顺序、14 张预算、服装分析、质检反馈、发布路径、状态机。

## 9. 本版限制

- 一次生成仍可能改姿势/背景；提示词和参考图只能降低概率。
- 选脸是视觉模型判断，遮挡/侧脸可能误判；最终仍以人工复核和 8 项质检为准。
- 没有人工 PS 上传（第二阶段）；当前只能在审核台通过/重新生成/放弃。
- 审核台只建议局域网使用，不要映射公网；默认无 TLS。
- 人脸素材必须已获授权，不要合成真实公众人物。
- 旧两段式任务已归档，不再运行；旧 `人工审核清单.md` 只作历史记录。
- 准确率验收：10 张黄金集，人工可用率 ≥80% 才算达标；70–80% 可小批量扩量；<50% 转局部重绘/专用试衣模型。
