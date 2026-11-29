# Persona 的 App 集成边界

Owner: `opl-persona`
Purpose: `persona_app_consumer_boundary`
State: `active_reference`

本文只定义 Persona contribution 的消费与审核边界。当前可调用 refs 归
[实现架构](architecture.md)及 Package descriptor；App 产品、导航、标准 renderer 和
发布验收归 `one-person-lab-app`，Framework projection 归 Framework，物理安装归原生 carrier。

## 动态贡献

Persona 使用角色无关的 `app_contributions`，不要求 `standard_agent` 身份。
App 读取 Framework 返回的 identity、presence、callability、data refs 和 action refs，
通过同一套标准视图消费任意合规 Package。未知 Package 不需要新增静态卡片或 package-id 分支；
单包无效或不可用只影响它和直接依赖，不阻断其他能力。

Package descriptor 声明入口不代表相应账号、vault 或网站已配置。Carrier installed readback、
Framework route readback、Provider Binding 健康以及 App 实际渲染是不同证据。
Persona 不在本仓保存 App 功能完成表、已安装包清单或其他 owner 的待办。

Framework 当前仅投影 `app_contributions.ui[]`。Persona 各视图均声明为现有
`settings.section` slot 中的 view，使用 `trust_tier=declarative`、`scope=root` 和
精确 view_id/contribution_id/sort_order。仅声明 views/navigation 不能挂载。
视图使用既有 list_detail、timeline、approval_diff，不新增平台 slot。

## 状态与动作

| 对象 | 决策与执行 owner | App 消费边界 |
| --- | --- | --- |
| 安装、更新、修复、卸载 | 配置的原生 carrier | 仅调用 Framework 投影的动作并回读；不自建 updater、resolver、installed lock、payload、LKG 或状态库 |
| 启用、停用 | 实际支持该操作的 carrier | 不从 manifest 推断一个通用开关 |
| 导航显隐、排序 | App preference owner | 不改变 installed truth；显隐不等于卸载或停用 |
| Resource Binding | 对应 Provider 与用户 | 显示 refs-only 健康和诊断，不复制凭据或资源正文 |
| Proposal | Persona | 显示来源、目标与精确变更，调用已声明动作 |
| 可恢复任务 | Persona 与各步骤的领域负责人 | 展示当前步骤、审核动作和回执，调用精确的任务检查入口 |
| 邮件、vault、网站写入 | 对应领域 adapter | 保留各自授权和回执，不由 App 直接执行领域写入 |

卸载是用户选择，普通启动、维护和更新不能自动装回；首次 Official Profile 安装或明确
Restore 由其平台 owner 处理。Package、Binding、凭据和外部数据具有独立生命周期。

## 审核投影

统一审核只统一视图语言。每项审核必须引用 Package identity、proposal/draft identity、
`data_ref`、`action_ref`、目标 owner、evidence/provenance、diff 或 draft fingerprint、
必要确认，以及执行后的 authority receipt。App 不持久化第二份领域审批状态。

所有 read 返回 `result:{kind:"data",state:"ready",data:{items:[...]}}`，data 还提供
`command_inputs:{action_ref:{input_schema,defaults}}`。输入沿用 string、object、string_list
和 string enum。UI 与 descriptor commands 及当前 view command_ids 取交集后呈现表单，
不按 package_id 推测字段，也不得执行来源投影中的外来动作。行级 actions 预填身份和当前
digest，不预填 approval_ref 或 external 确认。默认 Context 的 label_i18n、summary_i18n
由 locale 消费；自定义摘要没有译文时使用 summary 原文，不套用默认摘要的旧译文。

proposals 每项包含 id/title/summary/status/source_refs/proposal_digest、完整 proposal、
approval 及必要 receipt。approve/reject 必填 proposal_id、approval_ref、expected_digest。
Memory 管理默认显示 candidate/approved，status=all 可审阅 forgotten；Context 只组装
approved 且来源仍有效的派生记录，编辑记忆须重新审核。人物、记忆与自定义 Context 表单
保留 `source_versions`（知识 ID 到精确 SHA-256 的映射），不能由 renderer 自动填充猜测版本。
Framework 判定来源无效时，管理视图保留修复身份但隐藏旧摘要内容；消费方显示
`excluded_knowledge` 的局部缺口，不从旧表单输入恢复被隐藏的内容。

用户把草稿修改限定在本次时，Persona 直接沿用该次定稿。需要长期沿用时，调用
`communications.mail.v1#draft.feedback.propose`，把初稿和定稿的引用及版本带入同一个
笔记差异提案。Studio 通过现有提案视图显示变更和审核动作。写回成功后，由 Persona 的
学术邮件上下文读取 Framework 接受的新版本。

「可恢复任务」使用同一套列表、详情和动作。用户可打开当前步骤的提案进行审核。
执行前把已核对的目标窗口带到前台。如果提交结果待核对，视图会提供「核对当前步骤」，
读回原页面的回执。后续笔记等步骤继续走各自的应用入口，再从同一任务更新进度。
操作与输入合同见[对外专业工作](external-professional-work.md)。

Obsidian read model 提供当前 notes.write binding；只有一个时可预填 binding_id，不默认
授权。用户先批准提案，再通过 note.authorize 对精确 proposal/digest/binding 提交独立
approval_ref 和 confirmation=confirmed。已有授权覆盖当前精确目标与改动时，受托维护者可记录
该依据完成授权步骤，无需再次向用户提相同问题；缺失或扩大授权范围时才请求确认。
owner 持久化 scope-bound approval，note.apply
随后引用 external_approval_ref，无需手填授权对象。自动化可改用独立 external_approval
对象，两种输入必须且只能选一种。资源重绑定、digest 或文件前提失效均拒绝执行；成功后
显示真实 readback receipt。普通 proposal approval 不允许 send/publish，也不会自动 apply。

Persona proposal 的批准只允许该精确 proposal 进入相应 adapter。网站本地 apply 不等于发布；
Obsidian 写入需要 Binding scope、proposal digest 与目标文件 precondition；邮件草稿审核
与发送是两个动作：

```text
Persona proposal / context review
  -> MailX draft creation (`mailx_draft_reply` / `mailx_draft_create`)
  -> MailX desktop review/edit
  -> current draft fingerprint (`mailx-draft://...?revision=...`)
  -> explicit send approval
  -> authoritative send readback (`mailx_outbox_read`)
```

App 不绕过邮件执行端发信，也不绕过网站或知识库 adapter 写入。缺少可执行 owner handler 时，
显示 owner 返回的局部不可用状态，不根据描述文本补造成功结果。

## 集成验收

在目标主机上分别回读 carrier state、Framework contribution route 和 App 可见视图。
用未知合规 Package 验证通用路由，用局部失败验证其他能力可继续使用。
维护动作只由投影 route 到达 carrier；普通 invocation 不触发更新，卸载选择跨重启仍保留。
审核项必须将实际确认、owner action 与最终回执连起来。

验收只证明被实际执行的范围；源码、模拟输入、descriptor 或历史截图不能证明私有 Binding
可用、外部写入完成或 App 已发布。跨仓下一动作由各 owner 的当前合同决定。
