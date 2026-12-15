# P6-39 剩余 52 项 Shopfloor 服务

[逐项记录](shopfloor-p6-39.csv)保留本轮初始范围。对照现场匿名 GET 获取的 52 份 Swagger，文件 SHA-256 均与原快照匹配。使用标准 Designer 的 CDODefinition 提取 [249 个 CDO 的编号、父类和抽象标志](shopfloor-cdo-types.json)。标准模型可能与部署自定义项不同。

| 数量 | 处理方式 | 调用边界 |
| ---: | --- | --- |
| 27 | 抽象类 | 按具体子类查找注册工具，不对抽象根提交 |
| 11 | 框架父类 | 路由到已有具体业务入口，未确认父类的独立写入效果 |
| 1 | HistoryViewTxn | 在 update_catalog_item 增加原生重排方式 |
| 1 | ExportImportController | 复用已封装的停止、恢复、重启事件，未接入根 POST |
| 7 | 只读预检 | SPC 自动处置、权限、两种冲销、跨站开工和两类审批均保留原业务限制 |
| 2 | 契约受限 | ModifyProcessObject、UpdateEventChecklist 仍缺少可验证的修改或保存契约 |
| 3 | 系统触发、从属或弃用 | AutoHold、RemoteReceive、V4_ChangeAttribute 不开放独立提交 |

本轮新增 1 个独立主事务调用链。按根 POST 统计，198/249 已接入，51 个没有直接调用链。其余 51 个可查询服务关系、限制和历史，不将这些读取计为根 POST 覆盖。现有 452 个工具。

## 按服务核对

调用 get_shopfloor_transaction_context。service 使用服务名，允许大小写差异。默认只读本地目录。children 返回下一层服务，concrete_service 可直接指定后代，跨类请求会被拒绝。只返回当前已注册、有工具策略且未禁用的调用链。目录不调用业务工具，不授权写入。

```json
{"service":"BusinessProcessTxn","concrete_service":"StartChangePkg"}
```

live_contract=true 仅读取指定服务 Swagger，返回请求模型、必填项、指定字段的类型和只读标志、快照匹配结果。字段存在不能证明业务允许修改。

```json
{"service":"ModifyProcessObject","live_contract":true,"fields":["processObjectDetails","qualityObject"]}
```

txn_id 只接受 16 位十六进制原事务 ID。读取该事务最多 50 条 HistoryMainline，按类型名、类型编号和继承链匹配，保留失败、冲销标志及其他行数。没有主历史、数量超限、编号不符或记录重复均不确认。不能代替原工具的专用回执或重试授权。

## 主历史列重排

Designer CLF 3186 加载指定 HistoryViewMaint。仅当已有主历史明细且字段列表非空时替换其 UIFields。先用 get_catalog_item 核对视图身份和完整原顺序，再通过原有需确认的 update_catalog_item 指定 HistoryViews、instance_id、expected_name，并传以下字段。

```json
{
  "history_view_path":"HistoryViewTxn",
  "original_ui_fields":["TxnDate","ContainerName"],
  "fields":{"histViewHistMainlineDtl":{"uiFields":["ContainerName","TxnDate"]}}
}
```

默认保留 modeling 路径。原生方式仅允许重排 2 至 100 个无重复的现有列，拒绝增删、同序、混用其他配置及原顺序漂移。核对两端契约后只提交一次。只有原请求标记回显与独立回读同时吻合才报告 response_and_readback_matched。读写间没有服务端原子锁，响应不完整或超时按 unknown 核查，禁止自动重试。未向现场提交任何业务变更。
