# Build 核算（DOC-041）

`scripts/build_accounting_cli.py` 负责从 Git 快照生成候选、校验并核算；`scripts/task_list_cli.py` 负责记录核对后的结果。核算不会写项目台账、版本文件或 Git 索引。只有指定 `--output` 或 `--report` 才创建输出文件；不覆盖任何现有路径，包括 Git 忽略的文件。

## 快速核算与两阶段确认

```bash
BUILD_CLI="$SKILL_DIR/scripts/build_accounting_cli.py"
python3 "$BUILD_CLI" --repo . --baseline HEAD --format json
python3 "$BUILD_CLI" count --repo . --baseline 8f0a0cd --target 37ca88a
python3 "$BUILD_CLI" scan --repo . --baseline HEAD \
  --config build-accounting.json --output /tmp/build-manifest.json
# 核对候选后，仅编辑 decisions / groups / splits / features / actions。
python3 "$BUILD_CLI" count --repo . --config build-accounting.json \
  --manifest /tmp/build-manifest.json --report /tmp/build-report.md
python3 "$SKILL_DIR/scripts/task_list_cli.py" update --file task-list.md \
  --id CHK-123 --notes-file /tmp/build-report.md
```

- 不写子命令等同于 `count`；不传清单则按机械候选核算，保留待核对项而不计分。
- 默认基线 `HEAD`，目标为当前工作区（含已暂存和未暂存的最终内容，默认也含未跟踪文件；`--no-untracked` 可关闭）。指定 `--target` 时，两端均以已解析的提交 SHA 读 Git 对象，不使用工作区内容；项目规则始终由显式 `--config` 提供。
- 基线 Build 从提交标题的 `Build<数字>` 解析，可由规则文件的 `baseline_build` 或 `--baseline-build` 覆盖。基线 Build 和人工采用的 Build 都必须是非负整数。带清单的 `count` 默认复用清单的基线、目标模式和基线 Build，显式传入引用或 Build 时必须与扫描一致。提交、工作区有效文件内容、项目规则或候选变化后应重新扫描；未跟踪的清单本身不计入它所确认的快照。
- `scan` 省略 `--output` 则输出 JSON 到终端。相对 `--output` / `--report` 路径以 Git 仓库根目录为基准，相对 `--config` / `--manifest` / `--actions-json` 以命令调用目录为基准。推荐将清单、动作证据输入和报告放在仓库外，避免影响工作区候选；重复核算请使用新的输出路径。
- 其余旗标：`--feature-registry FILE` / `--no-feature-registry` 覆盖规则文件的 `feature_registry`；`--source-glob`、`--test-glob`、`--fixture-glob`、`--script-glob`、`--config-glob`、`--doc-glob`、`--exclude-glob`（均可重复）覆盖对应默认 glob；`--max-file-bytes` 与 `--no-count-deleted` / `--count-deleted`（后者为兼容旧参数）等价于同名规则键；`--lang zh|en` 只切换报告语言。完整列表见 `--help`。

## 五类计分

| 类别 | 每项计 1 | 排除或复核 |
| --- | --- | --- |
| `code_feature` | 实质变更的函数、方法或独立功能；功能登记项的新增、实质修改、删除 | Python AST 忽略排版；嵌套函数体独立比较；纯搬迁和纯改名排除。无法判断的模块级变更留待确认；非 Python 函数提取是启发式 |
| `test_script` | pytest / unittest / Vitest 用例定义、夹具、夹具数据、实质变更的独立测试或工具脚本 | 参数化运行数量、仅改 `parametrize` 装饰器或 `.each` 参数数据不计；新增测试模块默认不和已有用例／夹具双计；同一夹具跨文件纯搬迁排除 |
| `config` | 有独立作用的配置变更；默认文件级，单文件多项可用 `splits` | 同步设置按项目归组。JSON、TOML、YAML 解析成功时比较结构和类型；解析不可用时保守按文本判断 |
| `doc` | 默认每份有实质变更的文档；同内容的流程说明、图示、导航可确认归组 | 排除同内容副本（包括新增文档与基线中未改动的原件字节相同）、内容不变的搬迁、无意义的换行与边缘空白；保留可能改变 Markdown 结构的缩进和硬换行 |
| `action` | 项目工序目录中明确纳入、已完成且有证据的工序 | 缺目录、状态或证据即拒绝；同 `process_id` 的重跑折叠为一项，报告保留每次证据 |

实质删除默认计分，`--no-count-deleted` 是代码和测试类别的兼容开关。台账、归档、备份、锁文件和冲突副本为强制排除；默认也排除缓存、测试输出和构建输出。TOML 结构比较需 Python 3.11+ 的 `tomllib`；YAML 结构比较需可导入 `PyYAML`，未安装或解析失败时不猜测语义等价。非 Python 正则识别不是语言编译器，重载、模板及复杂语法应复核。

Python 符号改名且修改函数体时，如果同一作用域只有一个位置换名，且签名未变，按一次实质修改核算。无法唯一配对的改名和增删仍按各自候选列出，供清单复核。

Vitest 默认识别 `*.test.*` / `*.spec.*` 的 JavaScript 和 TypeScript 文件，包括全局 `test` / `it`、从 `vitest` 导入的常见别名和静态套件下的用例。同一 `.each` 定义只计一次，测试代码不执行，也不加载项目的 Vitest 配置。解析时需要 PATH 上的 `node` 和从测试所在包能找到的 `typescript`（也可通过 `NODE_PATH` 指定已安装依赖）。缺解析器、语法错误或无法静态识别的定义列为待核对，不按文件补 1 分。仅影响测试识别，不改变生产 TypeScript 或 Vue 的计分方式。

## 项目规则：`--config build-accounting.json`

```json
{
  "baseline_ref": "HEAD",
  "fixture_globs": ["**/tests/fixtures/**", "qa/data/**"],
  "feature_registry": {"path": "design/features.json", "list_key": "features", "id_field": "id", "description_field": "description"},
  "config_groups": [{
    "name": "release-version",
    "globs": ["VERSION", "pyproject.toml", "README.md"],
    "cross_bucket": true,
    "line_patterns": {"README.md": "^Version:"}
  }],
  "doc_groups": [{"name": "intake-workflow", "globs": ["docs/intake.md", "docs/intake.svg", "docs/intake-nav.md"]}],
  "action_catalog": [{"id": "full-regression", "name": "全量回归", "require_evidence": true}]
}
```

- `source_globs`、`test_globs`、`fixture_globs`、`script_globs`、`config_globs`、`doc_globs`、`exclude_globs` 接受字符串或字符串数组，替换该类默认 glob；强制排除不受覆盖。`*` 沿用 `fleet` 规则，可跨目录；`**/` 也匹配仓库根。`target_ref` 可设置项目默认目标。非 Python 回退可用 `generic_function_patterns`、`generic_block_styles` 按扩展名配置。
- `config_groups`、`doc_groups` 用 `name`（同类唯一）和 `globs` 定义组。重叠匹配合并为一组，不重复计分。普通组只作用于已归类的文件；跨桶完整匹配会将文件作为配置。交叉用途的文档用 `line_patterns` 按**精确相对路径**指定行正则，只把匹配行的变化计入配置；其它正文仍走文档桶。若同一配置文件同时有独立改动，筛选合适的单文件候选并通过清单拆分，不要用宽泛同步组吞掉独立改动。
- 功能登记表默认不重复计入文档。Git 识别出登记表改名时，可指定旧路径或新路径，核算按两端各自路径读取登记表。仅历史兼容可启用 `count_feature_registry_as_doc` 或 `count_new_test_file_as_script`，使用时应在台账声明口径差异。`test_name_prefix`、`count_deleted_functions`、`include_untracked`、`max_file_bytes` 可覆盖默认行为。
- `action_catalog` ID 必须唯一；`require_evidence: false` 和旧 `require_action_catalog` 不会关闭 DOC-041 硬校验。`--actions-json` 接受动作数组或 `{"actions": [...]}`；旧 `--action` / `--actions-file` 自由文本不再计分。

## 清单结构与验证

`scan` 输出 `schema_version: 1`、`snapshot`（两端 SHA、模式、基线 Build、指纹）、`items` 及以下可编辑字段。`items` 不可直接编辑：每项有 `id`、`category`、`kind`、`change_type`、`status`、`dedup_key`、`rule`、`reason`、`title`、`files` 和 `evidence`。状态为 `included` / `excluded` / `needs_review`；硬排除不能改为计分。类别为上述五类，另有不计分的 `excluded` 和 `unclassified`。

| 可编辑字段 | 写法 |
| --- | --- |
| `decisions` | 对象，以候选 ID 为键，值为 `{"status":"excluded","reason":"与既有功能重复"}`；也可确认已归类的待核对候选，证据可补写 `evidence` |
| `groups` | 数组，每项 `{"id":"workflow","category":"doc","items":["doc:docs/guide.md","doc:docs/flow.svg"],"reason":"同一流程的文字和图示"}`；同一候选不得跨组重复使用 |
| `splits` | 数组，每项 `{"item":"cfg:project.toml","parts":[{"id":"timeouts","reason":"独立超时配置","evidence":["project.toml:timeout"]},{"id":"retries","reason":"独立重试配置","evidence":["project.toml:retries"]}]}`；仅可替换未归组的单文件配置候选，子项证据不得重复 |
| `features` | 数组，每项 `{"id":"new-workflow","item":"other-file:workflow.custom","reason":"独立工作流能力","evidence":["workflow.custom:report"]}`；选择未解决的源码或未归类候选，不得复用已计分或硬排除候选 |
| `actions` | 数组，每项 `{"process_id":"full-regression","status":"completed","evidence":["tests/results/20261126/summary.json"],"note":"可选备注"}`；状态只接受 `completed` / `已完成`，证据必须非空。CLI 校验证据字段，不代替人工确认所指证据确实支持完成结论 |

报告支持 `--format md|json|text`。变更文件范围按文件的主归类计一次，包含纯格式等排除计分项；文档中的版本行可在配置类计分，不会在文件范围中再计成一份配置文件。逐项 `items` 是归组、拆分、确认后的计分依据；JSON 同时保留按函数、夹具或文件划分的自动识别明细。拒绝项、去重项和待核对项不会进入增量；`--adjust 类别=±N --adjust-reason 理由` 作为单列人工校准保留，禁止修改动作分数。`--build-override N --build-override-reason 理由` 同时保留计算值、采用值和理由。

退出码：`0` 核算完成（可能仍有待核对项）；`1` Git 或运行错误（例如提交不存在）；`2` 输入、清单、证据或输出路径校验失败。不得把退出码 `0` 当作人工验收。

历史说明：PDF 项目 `53d8294` → `ddf525f` 的 Build1488 / 1490 是当时的台账校准记录，不是新版 CLI 的固定预期。新版不默认重复计算测试文件和功能登记文档，未提供合格动作证据也不会补分；如有复算差异应附明细，不回写历史记录。
