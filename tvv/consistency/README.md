# 接口一致性

本模块在 TVV 内独立实现，不依赖 TokenBench、EvalScope、模型 SDK 或外部工具服务。使用网页环境已有的 `httpx==0.28.1`，需要 Python 3.11+。

## 套件组织方式（厂商套件 → 协议分组）

顶层**测试套件按厂商划分**，所有厂商共享**完全一致的三大协议通用底座**（Chat Completions 34 项 / Messages 25 项 / Responses 25 项，含多模态 VLM、输入 Token 加工探测、四档前缀缓存命中探测 `3K/16K/60K/115K` 与 `<think>` 透传），仅额外追加各自 2~15 项厂商专属参数：

| 厂商套件 | ID | Chat Completions | Messages | Responses | 本厂专属追加项 |
|---|---|---:|---:|---:|---|
| **智谱（GLM）** | `zhipu` | 41 项 | 25 项 | 25 项 | +7 项：`request_id`、`do_sample+temperature`、`chunk_include_usage`×2、`thinking=disabled`、`clear_thinking=false/true`（流式工具带 `tool_stream=true`） |
| **DeepSeek** | `deepseek` | 36 项 | 25 项 | 25 项 | +2 项：`prompt_cache_hit/miss_tokens`、`thinking.type=disabled` |
| **Kimi（Moonshot）** | `kimi` | 49 项 | 25 项 | 25 项 | +15 项：Kimi K3.1 Pro 准入规范专属项 |
| **MiniMax** | `minimax` | 35 项 | 26 项 | 25 项 | +2 项：OpenAI `reasoning_split=true`、Anthropic `output_config.effort` |

> 提示：直连厂商官方时，不同协议往往对应不同的 Base URL（页面协议面板标题会标注官方基址），请按当前测试对象地址勾选对应协议；测试聚合网关时可跨协议同测。旧版本历史任务报告仍可在“结论与历史”中只读查看。

## 执行与判定原则

- **双平台直比**：用例顺序执行，单用例内 A/B 并发发送；不自动重试，单请求默认总超时 300 秒（可配 1–900 秒）。
- **A 实测为基准 + 三级差异分级**：平台 A 的实际行为是唯一比较基准，用例预设断言仅作辅助说明。检测到的不一致项自动按严重程度分为 **A 级 · 严重（影响使用）**、**B 级 · 建议对齐**、**C 级 · 可忽略** 三个等级，并在报告顶部统计与筛选。截断/工具调用无正文时 `""` 与 `null` 视为等价；HTTP 501 识别为确定性“未实现”参与 A/B 对比；所有测试图片均为代码内置 256×256 纯色 PNG，零外部下载。

## 验证

```bash
.venv-web/bin/python -m pytest web/tests/test_interface*.py -q
```
