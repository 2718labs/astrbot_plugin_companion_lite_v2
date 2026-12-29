<p align="center"><img src="logo.png" width="88" alt="CompanionLite V2 Logo" /></p>

<h1 align="center">CompanionLite V2</h1>

<p align="center"><strong>让 Bot 记得你如何对待它，在下一轮回应时有自己的分寸。</strong></p>

<p align="center">面向 AstrBot 私聊场景的轻量情感陪伴与关系演化插件。关系可以从陌生走向熟稔，也会因单向索取、冒犯或边界施压而冷却，并在可靠修复后逐步回暖。</p>

<p align="center">
    <a href="https://github.com/AstrBotDevs/AstrBot"><img src="https://img.shields.io/badge/AstrBot-Plugin-5B67F1?style=flat-square" alt="AstrBot Plugin" /></a>
    <a href="https://github.com/2718labs/astrbot_plugin_companion_lite_v2/releases"><img src="https://img.shields.io/badge/dynamic/yaml?url=https%3A%2F%2Fraw.githubusercontent.com%2F2718labs%2Fastrbot_plugin_companion_lite_v2%2Fmain%2Fmetadata.yaml&query=version&label=release&color=7357D9&style=flat-square" alt="Release" /></a>
    <a href="https://www.python.org/"><img src="https://img.shields.io/badge/Python-3-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3" /></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-2F855A?style=flat-square" alt="MIT License" /></a>
  </p>

<p align="center">
    <a href="#核心能力">核心能力</a> ·
    <a href="#架构一览">架构一览</a> ·
    <a href="#安装与启用">安装使用</a> ·
    <a href="docs/semantic-design.md">语义设计</a> ·
    <a href="CHANGELOG.md">版本变化</a>
  </p>

## 产品定位

CompanionLite V2 关心的是「接下来愿意怎样和这个人相处」。它不替主人格写回复，也不把相处次数直接换算成亲密身份。

- 同一份报告问了三处修改，可以继续谈。连续换新任务时，可以只帮眼前这一件、说出自己的偏好，或拒绝额外投入。
- 带着试过的结果回来，主人格在接下来一两轮能注意到这次回应。不自动加分，也没有固定的夸奖台词。
- 明确说过不愿意，对方仍然施压，已经建立的边界优先。正式关系也不例外。
- 如果是误会，允许用新事实纠正原判断；确有伤害时，要看后来的行动。不会凭等待天数自动和好。

**当前版本 2.2.0。默认是 `observe`：会记录私聊并请求分析模型，但不改主人格的请求。** 如果暂时不想发送消息给分析模型，请先关闭「启用私聊捕获」。

## 从 2.1.x 升级

建议先在停止写入时备份本插件的数据目录。新版沿用 V2 的 SQLite 文件，增加私聊窗口与人格的对应表，不读取或迁移 V1、LivingMemory 等插件的数据。

1. **一份旧档只有一个明确的正式绑定**：首次加载时自动接到对应人格，原档案和消息保留。
2. **没有绑定或有多个绑定**：在档案名册显示为「旧档待认领」。不会自动给任何人格使用，也不会自动重建。
3. **要沿用待认领的旧档**：在该人格首次普通聊天或新建绑定**之前**，由管理员在原私聊切到正确的人格，发送 `/clv2_claim`。核对名字，60 秒内发 `/clv2_claim 确认`。认领不调用模型。
4. 不想沿用就直接聊天，新人格会建独立档案。已有独立档案时不会合并或覆盖；旧档仍可查看。旧档本来就混有多个人格时，无法自动拆分，请勿贸然认领。

如需回退，停写后配合升级前的数据备份还原；旧版本不理解按人格拆开的档案，不能靠换回插件代码把它们合并。

## 核心能力

| 能力 | 如何判断 | 如何查看或更改 |
| --- | --- | --- |
| 档案隔离 | 同一完整私聊窗口（UMO）内按生效人格分开保存消息、感受和关系；窗口开关共享 | 左侧按用户、平台或人格查找；「相处设置」每个窗口只有一个开关 |
| 关系演化 | 熟悉、信任、亲和分别变化；模型只提交证据，代码核对轮次、强度、边界和分值 | 查看最近变化、出处和三项数值；每个人格可预览并应用四档起点 |
| 修复与更正 | 同一行为不会算两次修复；有针对性的反证只撤回可核实的那次误判 | 查看问题、修复阶段及小总结历史，按需展开对应轮次原话 |
| 正式关系 | 每个人格最多只有一个正式窗口，不能靠刷分获得 | 管理员在对应私聊绑定或解除；解除不删除历史 |
| 语义投影 | 将状态编译为投入、关系、处境、感受、表达五个字段 | 对比「下一轮预览」与「上次编译」，区分预览和已写入请求 |
| 可选联动 | 仅在确有边界压力时向主模型提供沉默选项 | 「相处设置」查看接管状态，工程诊断区分请求与实际执行 |

## 架构一览

![CompanionLite V2 对话管线](docs/assets/pipeline.svg)

每个完整来回指一条用户消息及其配对的最终回复。每六轮，第 2、4 轮做小总结，第 6 轮只做大总结。普通消息不在主回复前额外请求分析模型。完整判定规则见[语义与状态设计](docs/semantic-design.md)。

## 安装与启用

需要 AstrBot `>=4.26.3`、可用的分析模型和私聊会话。插件没有额外的运行时依赖。

在 AstrBot 的插件管理页搜索「陪伴Lite V2」，或从 [GitHub Releases](https://github.com/2718labs/astrbot_plugin_companion_lite_v2/releases) 下载对应版本的源代码 ZIP，使用「从文件安装」。也可在支持从仓库安装的界面填写：

```text
https://github.com/2718labs/astrbot_plugin_companion_lite_v2
```

- 新安装先核对提供商和捕获开关。准备就绪后用默认 `observe` 完成几轮私聊，在插件页面检查判断依据。
- 确认后切换 `active` 并重载插件。静态解释协议进入系统提示，动态关系状态优先以临时文本附在当前请求里。写入请求不等于主模型一定采用。
- 不需要某个窗口参与时，在「相处设置」关闭该窗口：所有人格都停止记录、注入和分析，不删除已保存的完整来回。
- 仅关闭全局捕获时，停止记录新消息、严重复核、后台分析和手动分析。`active` 仍可只读已有档案；`observe` 不会写入关系提示。

### 数据与调用成本

- 默认数据目录：`data/plugin_data/astrbot_plugin_companion_lite_v2/`，主文件为 `companion_lite_v2.db`。里面包含近期私聊文本、关系摘要、判断记录与绑定，备份和管理页请限制访问。群聊不进入关系处理。
- 开启捕获时，近期对话和必要的关系状态会交给选定的分析提供商；深分析还可使用一小段人格文本。插件不再从拼好的主请求系统提示中截取参考。请先确认提供商适合接收这些内容。
- 普通完整对话的自动调度为 **每 6 轮 3 次**，不是第 6 轮再叠一次小总结。严重候选另计，每六轮至多两次复核。无效结果不在下一条普通消息里重试。次数不等于费用，实际消耗取决于输入输出和提供商。
- 管理员手动补做大总结、计算重建预览会另行调用模型。重建限 `observe` 且当前档未正式绑定。先显示可重放区间与调用上限，再决定是否计算。应用同一份有效预览不再请求模型。记录不全时无法恢复完整历史、原预设或逐条预检结果。

## 配置

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `operation_mode` | `observe` | 观察仅预览，`active` 允许注入 |
| `enable_message_capture` | `true` | 全局捕获和关系分析开关 |
| `min_message_length` | `1` | 进入缓冲的最短字符数 |
| `max_message_length` | `400` | 单条入库上限，超长时尽量保留首尾并注明截断 |
| `max_buffer_rounds` | `24` | 每份档案保留的完整来回数，范围 12–120 |
| `reflection_provider_id` | 空 | 留空用默认模型。指定但不可用时不切换到别的提供商 |
| `persona_prompt` | 空 | 显式参考会用于所有人格；留空时仅使用可取得的纯人格文本，最多 2,000 字 |
| `max_context_chars` | `340` | 五字段动态提示预算，范围 260–340 字符，静态协议另计 |
| `bridge_polite_silence` | `false` | 允许接管上游插件的私聊随机提示 |
| `silence_ignore_prompt` | 空 | 用内置模板，或自定义含 `{sender_id}`、`{minutes}` 的提示 |

### 可选：礼貌性沉默

需要启用 [polite_silence](https://github.com/KitsuneiMomo/astrbot_plugin_polite_silence) 1.2.0+ 且具备 `trigger_percent_private` 字段。仅在 `active`、捕获开启且桥接打开时接管。

接管会在运行时把上游**全部私聊**的随机注入概率设为 0，包括关闭陪伴的窗口；群聊概率不变。Companion 只在已启用的私聊里按边界状况给出沉默选项。关闭桥接或卸载时还原原值，期间手动改过则保留新值。记录到模型提出的沉默请求，**不代表上游已执行**。

## 管理员命令

仅限管理员私聊。下表以默认命令前缀 `/` 为例。

| 命令 | 作用 |
| --- | --- |
| `/clv2_status` | 查看当前人格的关系状态、沉默请求和最近编译文本 |
| `/clv2_claim` | 核对旧档案归属，再发 `/clv2_claim 确认` 认领 |
| `/clv2_reflect` | 尝试补做最近一个已完成、未结算的六轮周期；已结算不会再运行 |
| `/clv2_reset` | **立即**清空当前人格在本窗口的关系、消息、待处理交互和对应正式绑定。若需先核对，使用网页重置 |
| `/companion_bond` | 将当前私聊设为该人格唯一的正式窗口 |
| `/companion_unbond` | 解除当前窗口的正式身份，保留相处经历 |

## 调试页

在 AstrBot WebUI 的「插件页面」打开「陪伴Lite V2」，或在当前管理台域名后访问 `/#/plugin-page/astrbot_plugin_companion_lite_v2/debug`。

- **关系档案**：先看哪里变了，再点轮次核对原话。宽屏并排展示名册、档案、语义投影；窄屏改为顺序阅读。可直接跳到对话和诊断。重置、重建需核对目标和版本，切人或切页后确认失效。
- **相处设置**：按窗口启停、按人格设置起点。可搜索和排序最近更新的最多 1,000 份档案；同一个窗口的结果合并展示。点选「陌生人、点头之交、熟人、好友」先看三项变化，按「应用起点」才保存。窗口开关和联动开关即时保存。

页面每五秒静默同步。选中文字、输入或确认时暂停自动刷新。

## 项目结构

```text
astrbot_plugin_companion_lite_v2/
├── main.py                 AstrBot 事件钩子与入口，装配核心服务
├── config.py               配置读取与边界归一化
├── core/
│   ├── models.py           关系状态、证据类型与代码裁决
│   ├── timeline.py         证据轮次、修复去重与变化出处
│   ├── storage.py          SQLite 持久化、窗口与人格映射
│   ├── persona.py          人格解析与正式关系判定
│   ├── reflection_service.py  反思调度与执行
│   ├── silence_bridge.py   polite_silence 桥接
│   ├── webui.py            调试页 Web API 与档案管理
│   ├── commands.py         私聊管理命令实现
│   └── web.py              Web 请求/响应适配
├── llm/
│   ├── reflection.py       严重、轻量与深度关系分析
│   └── context_builder.py  五标签语义编译
├── pages/debug/index.html  关系档案与相处设置页面
├── docs/                   语义与状态设计
├── tests/                  状态、提示词、存储与 WebUI 测试
├── _conf_schema.json       AstrBot WebUI 配置定义
└── metadata.yaml           插件市场元数据
```

## 设计与文档

- [语义与状态设计](docs/semantic-design.md)：关系状态、调度、证据裁决、修复、绑定与五标签编译的当前设计契约。
- [项目状态](PROJECT_STATE.md)：当前运行状态、已验证结果和后续检查项。
- [版本变化](CHANGELOG.md)：从早期预览到稳定版的完整演进记录。
- [MIT License](LICENSE)

## 开发验证

使用已安装 AstrBot 和 pytest 的隔离环境，确保插件目录名为 `astrbot_plugin_companion_lite_v2` 且其父目录可导入。在插件目录运行：

```text
python -m pytest -q
python -m ruff check .
```

浏览器用例需要 Playwright，并将环境变量 `CLV2_TEST_CHROMIUM` 指向本机 Chromium 可执行文件。未提供时跳过这些可选用例，不会自动下载浏览器。测试使用临时数据库和模拟模型，不需要真实凭据。

## 致谢与友链

- [astrbot_plugin_polite_silence](https://github.com/KitsuneiMomo/astrbot_plugin_polite_silence)：礼貌性沉默执行端，桥接目标插件。
- [astrbot_plugin_sylanne](https://github.com/Ayleovelle/astrbot_plugin_sylanne)：实验性的关系演化插件，也是本插件桥接接管方式的参考实现。

<p align="center">
  <a href="https://github.com/AstrBotDevs/AstrBot">AstrBot Plugin</a> ·
  <a href="LICENSE">MIT License</a>
</p>
