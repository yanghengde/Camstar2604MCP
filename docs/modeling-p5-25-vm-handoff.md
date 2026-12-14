# P5-25 虚拟机只读核实单

请在承载 Camstar 的隔离虚拟机上只读核实下列问题。无需创建样本、提交表单、调用维护事件、删除记录或调整权限。保留当前会话身份，不提供凭据、业务名称、实例 ID、配置值或完整日志。

## 维护表单

从已部署版本的帮助、Designer 元数据或既有请求日志，核实空表单 RequestSelectionValues 的字段路径。优先检查 BillMaint 的 ObjectChanges.BillType 和 ObjectChanges.DefaultProductType、ProcessListMaint 的 ObjectChanges.Workstation 和 ObjectChanges.WorkstationGroup。再查 WhereUsedConfig 和 ChangePackageToAssign 在 Maintenance、SubentityMaintenance、SPCControlMaint 上是否需要具体类型或已有对象。只查候选来源，不关联或移除变更包。

请按服务名、字段表达式、是否必须提供上下文、响应层级、是否含 Name 和 InstanceId、分页字段、错误码和证据来源返回。若无既有样本，标注未确认。不要用其他账号重试。

## 删除影响

原工作区已确认容器缺陷原因、返工原因各一条可见样本被预查拦截，KPIMatrixs 未取到样本。请仅从现有管理界面或模型元数据确认 KPIEntry.KPIMatrixId 之外是否还有矩阵引用，以及两类原因是否存在自定义表、脚本或文本引用。请返回对象类型、引用表和字段、引用方式及是否存在可见隔离样本。不要改动或解除任何现有引用。

## 待开发证据

优先核对父子维护的集合 New 是否要求已保存的父对象、如何标明子记录以及服务如何回显绑定目标。对 ShopFloorSettingsMaint 核实 PUT 是否按字段合并、缺省字段是否清空、是否有并发标记。只引用已有材料，证据不足时保持未确认。
