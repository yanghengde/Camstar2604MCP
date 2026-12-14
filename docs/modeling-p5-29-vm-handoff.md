# P5-29 虚拟机只读核查任务

请在部署 Camstar Modeling API 的虚拟机上按下表只读核实，使用已授权的管理界面、部署文档、服务元数据和历史日志。不要提交表单、调用 POST、上传或下载文件、修改角色、配置、目录、证书或重启服务。无需在虚拟机安装 MCP 项目。缺少证据时标记“未确认”，保留原始日志在本机。

| 核查目标 | 已知现象 | 希望核实的证据 |
| --- | --- | --- |
| SPCControls | 原连接 GET /Modeling/api/SPCControls 和 /Modeling/api/SPCControls/$count 返回 2424886 | 核实 SPCControl 是否为非持久化类型、支持的父对象和读取方式。若已有合法实例，提供脱敏的来源说明，在现场保留实际 ID。不要创建样本 |
| 指定文件服务 | Swagger 仅声明 serviceName 字符串，无可选值 | 查找已启用且允许用于隔离测试的服务名称，核实其是否同时支持 CreateDocuments/Service/{serviceName}、Download/Service/{serviceName}/{documentName} 及带 /{revision} 的路径。按名称是否返回当前版，是否固定首版为 1，如何绑定文档身份和文件摘要 |
| 独立 Upload | POST /Modeling/api/Upload 的 multipart 字段为 files，HTTP 200 无法证明文件已持久化 | 从部署说明或既有记录核实暂存归属、返回引用、保存期限、清理机制、目录是否存在及服务身份是否有相应权限。只报告通过与否，不返回实际路径 |
| RolePermissionsMaint | 历史详情 GET 触发 Load 拒绝，MES 13369354 | 核实 RolePermissionsMaint 的授权标识及 PermissionType 是否可作候选。请勿扩权或使用其他身份探测 |
| 其余选择值 | 本轮只检查了 Swagger，未向 MES 发送候选 POST | 核实 RolePermissionses、SPCControls 的 ObjectToChange 是否接受带 name 的普通表单，以及四个 V4 安全服务是否允许空表单的 MaintenanceLevel、Factory。若有历史成功样本，仅返回字段名、类型、计数结构及枚举范围 |

请逐项返回产品版本、证据来源、时间与时区、结论、待核实问题和建议。不要返回账号、密钥、令牌、业务数据或文件内容。若确需变更，请另列原值、拟改值、影响范围和回退步骤，等待批准。

## 原 MCP 工作区复查

运行 `venv\Scripts\python.exe -X utf8 scripts\validate_modeling_p5_29.py` 只核对注册、契约及两个 SPC GET。确认服务和隔离范围后再单独决定是否设置 `CAMSTAR_DOCUMENT_SERVICE`。仅在确认暂存清理机制后评估 `CAMSTAR_ALLOW_FILE_STAGING=1`。这些开关本身不构成任何文件传输授权。
