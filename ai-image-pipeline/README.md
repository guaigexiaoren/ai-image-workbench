# AI 换图流水线（一次生成版）

把「衣服图 + 模特图 + 人脸图」一次生成：换脸、换衣、保留背景，一次图片调用完成，再按 8 项质检，合格后写入 `货号/AI成品/成功对比图/`，不合格进 `货号/AI成品/人工审核/` 或局域网审核台人工处理。

> 旧的两段式（先试衣、再换脸）已删除。旧任务已备份到 `run/archive/`，线上库已清空。
>
> 项目全貌、状态机、排错和验收记录见 [项目文档.md](项目文档.md)。
> 开发/运维硬约束见 [项目规范.md](项目规范.md)。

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
│       │       ├── 门襟/
│       │       ├── 袖口/
│       │       ├── 下摆/
│       │       ├── 肩部/
│       │       ├── 口袋/
│       │       ├── 拉链/
│       │       ├── 纽扣/
│       │       ├── 图案/
│       │       ├── 走线/
│       │       └── 面料/
│       ├── 模特图/               # 放几张跑几张；不跑的放 备选/
│       └── AI成品/
│           ├── 成功对比图/        # <模特名>_AI.jpg + <模特名>_对比.jpg
│           └── 人工审核/          # <模特名>_AI.jpg + <模特名>_对比.jpg
├── 下装/
│   └── 货号A/
│       ├── 衣服图/{整体,细节/{腰头,裤脚,裆部,侧缝,后袋,口袋,拉链,纽扣,图案,走线,面料}}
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
- `模特图/` 顶层每张图建一个任务；`模特图/备选/` 子目录忽略。
- 细节目录只认 16 个：`领口/门襟/袖口/下摆/肩部/腰头/裤脚/裆部/侧缝/后袋/口袋/拉链/纽扣/图案/走线/面料`；`裤头` 会自动归到 `腰头`。未知目录告警并忽略。
- 文件名不限，按自然序；关键图用数字前缀靠前。
- 成品写在任务组自己的 `AI成品/`。

### 自动开始的数量阈值

| 条件 | 默认 |
|---|---|
| `模特图/` 顶层图片 | ≥1 |
| `衣服图/整体/` | ≥1 |
| `衣服图/细节/` 合计 | ≥2 |
| `衣服图/整体+细节` 合计 | ≥6 |
| 项目 `人脸图/` | ≥4 |

- 达到阈值：扫描直接建任务，worker 自动开始。
- 不达标：只告警，不建任务（`clothing_too_few` / `detail_too_few` / `face_too_few` / `model_missing`）。
- 想暂停某个货号：放一个 `_暂缓.txt`，扫描跳过。

## 2. 环境与依赖

- macOS 12+ 或 Windows 10/11
- Python 3.11
- 图片缩放顺序：Pillow → macOS `sips` → Windows PowerShell `System.Drawing`；宽高读取用纯 Python。生成四格审核图需要 Pillow，`pyproject.toml` 已声明 `pillow>=13.0.0`。
- 不改 `.env` / `requirements.txt`

### Windows 安装

1. 安装 Python 3.11（python.org 安装包，勾选 Add Python to PATH），确认：
   ```bat
   py -3.11 --version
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
   py -3.11 -m app doctor
   py -3.11 -m app scan
   .\scripts\run.ps1
   ```
   如果 PowerShell 提示禁止运行脚本，用：
   ```bat
   powershell -ExecutionPolicy Bypass -File .\scripts\run.ps1
   ```
   也可以直接双击/运行 `scripts\run.bat`。

Windows 默认用 PowerShell 缩放图片；不装 Pillow 也能跑。素材多、图片大时，可选安装 Pillow 提速：
```bat
py -3.11 -m pip install Pillow
```

## 3. 配置

`config/config.json` 关键项：

```json
{
  "root": "素材",
  "image_model": "gemini-3-pro-image",
  "watermark_model": "gemini-nano-banana-2.1",
  "image_resolution": "2K",
  "llm_model": "gemini-3.8-flash",
  "generation_mode": "one_shot",
  "auto_publish": false,
  "nas_dir": "",
  "max_rounds": 2,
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
- `nas_dir`：可选。为空时只写本地；设置后按素材相对路径把 `AI成品/成功对比图/`、`AI成品/人工审核/` 镜像到 NAS。
- 密钥只从环境变量 `API88_KEY` 读取，推荐放 `~/.config/ai-image-pipeline/env`。

## 4. 命令

```bash
cd ai-image-pipeline

# 初始化数据库
/opt/homebrew/bin/python3.11 -m app init-db

# 环境自检
/opt/homebrew/bin/python3.11 -m app doctor

# 只扫描（不产生费用），看任务配对和告警
/opt/homebrew/bin/python3.11 -m app scan

# 手动跑 1 个任务
/opt/homebrew/bin/python3.11 -m app once --limit 1

# 启动完整服务：扫描 + 出图 + 审核台
./scripts/run.sh

# 只启动审核台，不跑任务
/opt/homebrew/bin/python3.11 -m app review

# 报告
/opt/homebrew/bin/python3.11 -m app report

# 回填对比图和 AI成品（可按项目过滤；--dry-run 只打印）
/opt/homebrew/bin/python3.11 -m app deliver --project 浪清 --force
/opt/homebrew/bin/python3.11 -m app deliver --dry-run

# 单任务
/opt/homebrew/bin/python3.11 -m app task list
/opt/homebrew/bin/python3.11 -m app task show 1
/opt/homebrew/bin/python3.11 -m app task approve 1
/opt/homebrew/bin/python3.11 -m app task retry 1 --from generate --note "领口要包边"
/opt/homebrew/bin/python3.11 -m app task abandon 1
```

审核台地址启动后打印，token 在 `run/review_token.txt`。

## 5. 生成与质检流程

1. **扫描**：按上表数量阈值检查每个任务组；达标才建任务。
2. **服装分析**：视觉模型看衣服整体+细节（最多 9 张），输出版型/面料/长度/细节关键词。
3. **选脸**：先做一次文本视觉调用，判断模特图里的脸是否可见、朝向哪边，再从项目人脸图里选角度最接近的 1 张。脸被手机/帽子/头发完全挡住、后脑勺、背面，直接进待复核，不产生图片费用。
4. **一次生成**：`模特底图 + 选中的 1 张人脸 + 服装整体/细节`，一次图片调用。参考图顺序：模特底图（图1） → 目标人脸（图2） → 服装整体 → 细节；14 张预算不够时丢细节，不丢底图和人脸。只带 1 张生成人脸是为了不让 4 张不同角度把人物“拉正”、改姿势；其余人脸仍用于质检。
5. **质检**：8 项（含 `face_identity`），并做比例硬校验（成品 vs 模特图标准画幅）。
6. **通过**：`auto_publish=true` 直接写 `货号/AI成品/成功对比图/`；默认 `false` 先进待复核，人工通过后发布。
7. **不合格**：失败原因写回一次生成提示词，最多重跑 1 次（`max_rounds=2`）；仍不合格进待复核。
8. **付费安全**：每次付费请求先写 `api_calls(prepared→sent)`；超时/断连/5xx/解析失败记为 `unknown`，任务转 `UNKNOWN_BILLING`，**绝不自动重发**。
9. **对比产物**：生成成功就立即保存 `<模特名>_AI.jpg`（先放 `AI成品/人工审核/`），QC 后补四格 `<模特名>_对比.jpg`（本次人脸 / 衣服正面 / 模特原图 / AI 成品）。pass/manual_pass 两张图进 `AI成品/成功对比图/`；fail/uncertain 两张图进 `AI成品/人工审核/`。失败红框+问题说明，通过绿色，待定黄色。人工通过后两张图会自动移到成功对比图并刷新为绿色。

## 6. 审核台

- 列表：待复核 / 计费不明 / 已发布 / 重做中。
- 详情：模特图、人脸图、衣服整体/细节（带角色标签）、成品、8 项质检、选脸结果、服装分析、参考图计划、API 台账。
- 操作：通过并发布、重新生成（1 次付费）、带备注重新生成、放弃。
- `auto_publish=false` 时，质检通过的任务也在待复核里，需要人工点“通过并发布”。

## 7. 用 mock API 零费用跑通

```bash
# 终端1：生成测试素材（新结构）
/opt/homebrew/bin/python3.11 tests/fixtures/make_fixtures.py --root /tmp/aiimg_mock

# 终端2：启动假 API
/opt/homebrew/bin/python3.11 scripts/mock_api.py --port 8899 --mode normal

# 终端3：临时配置 root 指向 /tmp/aiimg_mock、base_url 指向 127.0.0.1:8899
export API88_KEY=mock
/opt/homebrew/bin/python3.11 -m app once --limit 1
```

mock 模式：`normal` / `fail500` / `empty` / `timeout` / `qcfail` / `promptfail`。

Windows 把上面的 `/opt/homebrew/bin/python3.11` 换成 `py -3.11`，临时目录换成 `%TEMP%\aiimg_mock`。

## 8. 测试

```bash
/opt/homebrew/bin/python3.11 -m unittest discover -s tests -v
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
