# P6-24 变更包创建、更新与内容管理

新增 get_change_package_context 和 prepare_change_package，沿用 execute_resource_change 和 reconcile_resource_change。接入 5 个主事务，不涉及部署、激活或移动流程步骤。

## 使用范围

| action | 原生服务 | 业务输入与限制 |
|---|---|---|
| create | StartChangePkg | 新包名、当前责任人、已启用的固定流程版本及首步骤、ECO/ECN。创建空包，不指定已有包 ID |
| update | UpdateChangePkg | 指定原包 ID 和新的 ecoecn。只更新无附加配置空包的 ECO/ECN |
| add | AssignSingleCPContent | 指定一个未关联的建模对象，允许追加到已有内容的包，追加后最多 20 项 |
| add_batch | AssignChangePkgContent | 指定 2 至 10 个未关联对象，仅接受空包，按输入顺序一次提交 |
| detach | DetachSingleCPContent | 指定一个现有直接成员，仅解除其与当前包的唯一关联，不删除建模对象 |

1. 已有包先使用 get_change_package_context，传 package_name，可同时传 package_id 防止同名替代。返回 identity、包状态和直接成员。首版仅支持最多 20 个无版本、非引用的 Operation、WorkCenter、Factory 和 UOM。超限或成员类型不支持时不返回部分清单。
2. prepare_change_package 需要 action、package_name、owner_id、workflow_id、workflow_revision、step_id、comments。除 create 外还要传 package_id。创建及更新传 ecoecn，内容动作传 items，每项只包含 object_type、object_name 和 object_id。创建不依赖目标包预先存在，trackableName 和 trackableObject.name 均绑定新包名。
3. 预检核对所有者、打开状态、流程步骤、锁、前后依赖、审批、协作、签名、打印和通知。已有关联或被锁定的建模对象不能再次添加。批量服务的标准 UpdateAssignedInstances 会处理既有实例，当前入口仅向空包提交完整清单。单项移除显式限定 changePackages 为当前包。
4. 核对请求预览和原始状态后确认，execute_resource_change 重新读取并校验摘要，仅一次 execute=true。未知时禁止重发。原包 ID 与状态和移站计划共用互斥范围，未核实的创建计划还按包名占用。内容计划同时占用涉及的建模对象 ID。
5. reconcile_resource_change 按标记、原生服务、员工、冲销标志、历史主线和明细核实。创建要求同名新包 ID 与历史一致，更新要求版本推进且属性一致。内容操作按原始清单与目标对象核对增删范围，其他直接成员必须保持不变。历史无法关联时保留 unknown，当前状态不能单独证明成功。

## 契约与现场验收

[请求契约摘录](shopfloor-p6-24-contract.json)来自匿名 GET，未验证 TLS 证书，五份 Swagger SHA256 均与原审计清单相符。标准库 Base_InSite.mdb 用于核对类型、单项建模对象引用、批量实例清单及父服务关系。表字段对照 CamstarOntology 的 Database_Fields.csv。

本轮离线测试使用模拟数据库、预检和提交响应，未执行现场业务查询或写入。隔离环境先核对新包命名引用、首步骤、默认模板与 ECO/ECN 回显。再分别验证单项追加、空包批量分配及唯一解除，重点核实嵌套服务回显、内容操作后包版本增长、AssignChangePkgContentHistory 归属和实际成员变化。站点启用默认审批、实例锁、版本对象或已配置附加属性时，维持限制。

P6-21 基线剩余 9 个 P2 候选，建议随后核对 MoveStdChangePkg 和 MoveNonStdChangePkg 与现有 BPMove 服务的业务差异。
