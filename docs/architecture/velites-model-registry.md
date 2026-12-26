# Runtime-owned model discovery and velites provider registry

日期：2026-08-19｜状态：已落地

## Decision

Host 只声明 Agent 节点所需的 `runtime/provider/model`，不持有 provider endpoint、
协议方言或凭据。每台 Worker 对启用的 runtime 运行各自的模型发现 adapter，将发现结果
与本地 `models` allowlist 求交集，并把有效的 `(runtime, provider, model)` 三元组注册给
Host。Host 仅把任务交给声明了同一三元组的 Worker（capability 匹配已随 issue #284 退役）。

velites 的单一事实源是 `~/.velites/models.json`（`VELITES_MODELS_PATH` 可覆盖）：

```json
{
  "providers": {
    "sqai": {
      "api": "openai-completions",
      "baseUrl": "https://llm.example/v1",
      "apiKey": "$SQAI_API_KEY",
      "models": ["kimi-k2.6"]
    },
    "openai": {
      "api": "openai-completions",
      "baseUrl": "https://api.openai.com/v1",
      "apiKey": "$OPENAI_API_KEY",
      "models": [{
        "id": "o3-mini",
        "maxOutputTokens": 32000,
        "outputTokensParam": "max_completion_tokens"
      }]
    },
    "anthropic": {
      "api": "anthropic-messages",
      "baseUrl": "https://api.anthropic.com",
      "apiKey": "$ANTHROPIC_API_KEY",
      "anthropicVersion": "2023-06-01",
      "models": [{
        "id": "claude-sonnet",
        "maxOutputTokens": 16384,
        "thinkingBudgets": {"low": 1024, "medium": 4096, "high": 8192}
      }]
    }
  }
}
```

模型条目可写成裸 id 字符串，或带方言参数、输入能力声明的对象（未知键一律拒绝）：

- `maxOutputTokens`：两种 API 的单次输出上限默认值。节点/CLI 显式下发
  `--max-output-tokens` 时优先于该默认值（#771）；OpenAI-compatible 在两者都未配置时
  不发送上限字段并沿用服务端默认，Anthropic 在两者都未配置时仍使用既有 8192 兜底；
- `thinkingBudgets`：`anthropic-messages` 的 thinking 档位预算；
- `outputTokensParam`（#1093，仅 `openai-completions`）：解析后的单次输出上限写进请求体的
  哪个字段——`max_tokens`（缺省，Kimi / DeepSeek 等多数兼容服务）或
  `max_completion_tokens`（OpenAI o-series 等推理模型，收到 `max_tokens` 会直接拒绝请求）。
  无论上限来自节点/CLI 还是 `maxOutputTokens` 都按此字段选择；未配置上限时两个字段都不发。
  在 `anthropic-messages` provider 上声明非缺省值会让 registry 加载失败（该方言恒用
  `max_tokens`，声明不会生效）。

图片输入有两种等价声明。现有 `capabilities` 写法继续有效：

```json
{"id": "verified-vision-model", "capabilities": ["image-input"]}
```

也可使用常规 `input` 写法（#1665）：

```json
{"id": "verified-vision-model", "input": ["text", "image"]}
```

`input` 缺省等价于 `["text"]`，当前只接受 `text` 和 `image`，必须包含 `text` 且不得重复；
空数组、裸 `image`、未知模态、重复模态、重复模型字段、错误类型和未知字段（包括第三套
`modalities` 字段）均在加载时 fail-fast，错误包含模型 ID 与字段名且不输出凭据。`input` 包含
`image` 时归一化为现有 `image-input` capability；两字段并存时有效能力取并集，因此
`input: ["text"]` 不会撤销
`capabilities: ["image-input"]`。不会根据模型名或 provider 推断图片能力，也不会推断
audio/video。

`resolve` 与运行时能力判断使用上述归一化结果。`read_media` 仍只检查有效 `image-input`：
缺省 `input` 或 `input: ["text"]` 时保持 fail-closed；该声明不改变工具白名单、sandbox 或
模型路由。

`apiKey` 可为 0600 文件中的字面值；推荐使用精确的 `$ENV` / `${ENV}` 引用。模型发现
会解析凭据引用：引用缺失即探测失败，该 runtime 不广播任何模型，不会领取 Agent 任务。
Docker 部署通过 `VELITES_PROVIDER_ENV_FILE` 指向的独立 0600 env file 把这些引用变量
注入 Worker；默认可选读取 git-ignored 的 `deploy/velites-provider.env`。Compose 自身的
`deploy/.env` 仅负责变量插值，不能替代该容器凭据注入通道。

### 从 0.1.x 迁移

0.1.x 的 `~/.velites/config.json` 只有 `base_url` / `api_key`，不能为 Worker
声明可领取的 provider/model。升级到 0.2.0 时：

1. 先升级 Host，再升级 Worker；
2. 保留旧文件作备份，新建 0600 的 `~/.velites/models.json`；
3. 将 `base_url` 迁到 provider 的 `baseUrl`，`api_key` 迁到 `apiKey`，
   并显式填入 `api` 方言与可用模型；provider 名必须与 Agent 节点及
   Worker allowlist 中的名称一致；
4. 运行 `velites models list --json` 验证，然后重启 Worker 触发重新发现。

例如旧配置对应 `sqai` 且 Worker 允许两个模型，可以用 `jq` 避免在
终端回显密钥：

```bash
cp -p ~/.velites/config.json ~/.velites/config.json.pre-v0.2.0.bak
tmp="$(mktemp)"
jq '{providers:{sqai:{api:"openai-completions",baseUrl:.base_url,apiKey:.api_key,
  models:["deepseek-v4-flash","kimi-k2.6"]}}}' \
  ~/.velites/config.json > "$tmp"
install -m 600 "$tmp" ~/.velites/models.json
rm -f "$tmp"
velites models list --json
```

迁移完成后旧 `config.json` 不再被读取，可只留作备份。如果 `apiKey` 改用 `$ENV`
引用，原生 Worker 需在启动环境中提供该变量；Docker Worker 按上文使用
`VELITES_PROVIDER_ENV_FILE`。

**Deprecation 状态（#602 → #1102，已移除）**：`config.json`（连同 `VELITES_BASE_URL` /
`VELITES_API_KEY` env 覆盖）曾是仅供直调 CLI 的迁移桥——结构上进不了 Worker
模型发现。velites 0.5.4（主仓 0.7.12）起直调使用该文件或 env 时 stderr 打
deprecation 警告；#1102 起桥已移除（`config.rs` 与 lib.rs 的 gateway 兜底分支一并
删除，随 0.5.8 之后的下一个 velites 版本发布）。此后 velites 不再读取该文件与这两个
env：没有 `models.json` 时任何 provider（含 `gateway` / `openai_compat`）直调都以
退出码 2 报错，错误信息指向 `models.json` 路径与本节迁移方法。仍依赖旧文件的直调
环境须先按上文迁移再升级 velites。

## Runtime adapters

- velites：`velites models list --json`；
- Pi：`pi --list-models`，其文本方言只在 Pi discovery adapter 内解析。

一个 runtime 探测失败只降级该 runtime；其他 runtime 和 code 执行池继续工作。运行态
effective models 不回写持久化 YAML。Worker 重启或 runtime/allowlist 配置变更会重新探测。

Worker `models` 字段现在是 runtime-scoped allowlist：

```yaml
runtimes: [pi, velites]
models:
  - runtime: velites
    provider: sqai
    model: kimi-k2.6
```

某 runtime 没有 allowlist 条目时允许它发现的全部模型。旧的 `provider/model` 条目在加载时
扩展到当时启用的全部 runtime。Worker 协议 v3 注册三元组；Host 读取缺少 runtime 的旧行时
按 runtime wildcard 兼容，但所有新 Worker 都发送显式 runtime。

注册响应同时返回 `host_protocol_version`。v3 Worker 拒绝缺少该字段或版本低于 v3 的
Host，因此滚动发布必须先升级 Host、再升级 Worker；这避免旧 Host 接受 v3 请求后静默
丢弃 `runtime`，把仅属于 velites 的 provider/model 错投给 Pi。

## Provider drivers

velites 保留 crate 内的 `Provider` trait，并实现：

- `openai-completions`：OpenAI-compatible Chat Completions、SSE、tool calls、
  `reasoning_effort`，输出上限字段按模型 `outputTokensParam` 选择（#1093）；
- `anthropic-messages`：Anthropic Messages API、`x-api-key` / `anthropic-version`、
  content blocks、streamed `input_json_delta`、tool use/result、cache usage、stop reason，
  以及 thinking level 到模型 `thinkingBudgets` 的映射。

Host 下发的 provider 名称原样传入 velites并记录到事件中；不再把 `sqai`、`deepseek` 等
静默改写成 `gateway`。`gateway` / `openai_compat` 与其他 provider 一样只从
`models.json` 解析（旧 `VELITES_BASE_URL/VELITES_API_KEY` 迁移桥已随 #1102 移除）。

## Quality Impact

- Rust 单元/集成：registry 解析、凭据 fail-closed、模型发现 CLI、OpenAI 兼容回归、
  `input` 非法矩阵、混合模型条目与 `capabilities` 并集，以及不同 cwd 下真实 CLI +
  独立临时 registry + MockServer 的 `read_media` 图片往返和纯文本 fail-closed（#1665）、
  真实 CLI + 临时 registry + MockServer 的默认值/显式覆盖/方言/缺省请求体矩阵（#771）、
  Anthropic request/message/tool/SSE/usage/stop 映射；
- Worker 单元：每个 runtime 独立命令、allowlist 交集、单 runtime 故障隔离、Pi 文本方言；
- Host 契约：v3 三元组规范化、旧二元声明兼容、同 provider/model 的跨 runtime 隔离；
- 既有 `tests/workflows/test_velites_command.py` 固定 provider 原样传递；
- 交付前执行 `./scripts/check-quick.sh`，纯 Rust 另执行 `cargo test`。
