# P6-13 主事务分级、批量重开与发运

[分级清单](shopfloor-p6-13-priorities.csv) 固定记录 P6-12 的 134 项基线。抽取 Swagger 根模型 required，逐项对照分组 SHA256。未声明必填不表示可以空请求。下载使用未验证证书的匿名 GET，未向现场提交业务请求。

| 分级 | 数量 | 取舍 |
| --- | ---: | --- |
| 已接入 | 2 | Opens、Ships 可复用批量锁、原生预览、成员历史及单笔状态证据 |
| P1 | 11 | 优先核实零件申请、活动执行、日志追加及批量改名的专用明细与历史 |
| P2 | 35 | 流程、库存、打印或附件等依赖多对象、设备或外部状态 |
| P3 | 32 | 涉及部署、跨站、审批、通知或过程控制，须明确权限与副作用 |
| 待辨明 | 54 | 可能为基类、与既有动作等效或缺关键保存字段，保留缺口 |

优先级为工程判断，未完成现场验收。下一批建议从 PartRequest、PartRequestAcknowledge 和 PartRequestCancel 入手，先核实 requestOrder、resource、邮件配置和历史状态。后续最新缺口以 [主事务审计](shopfloor-primary-gaps.csv) 为准。

## 批量计划

沿用 prepare_container_batch，containers 显式提供 2 至 8 个不重复的 name 和 instance_id。限无冻结、无层级关系、未进站、未返工、无次计量余额的独立容器。

- reopen 要求全部已关闭且 reason_name 对应有效状态原因。固定 status=1、includeChildren=false。按原 ID 核实活动状态和唯一未冲销历史。
- ship 要求同厂、已完工、活动状态且明确 shipment_destination。固定 containerStatus=3。Ships 未公开单笔 moveAllQty 参数，禁止传入部分数量。逐项核对在途状态和 MoveHistory 的事务关联、目的地、全量标志、数量和单位。仅验证 MES 发运记录，无法证明实际交付。

两项均要求原生 execute=false 回显清单和参数，签名要求不明时拒绝。核对确认摘要后用 execute_production_station_transition 提交一次，使用 verify_production_transaction 核验。部分成功或历史不完整时保留未知状态和占用，不重新提交。

隔离环境验收应核对关闭容器状态视图、批量父子事务历史类型、目的地派生、在途余额与步骤是否保持，以及签名回显。离线测试使用契约摘录和模拟记录。
