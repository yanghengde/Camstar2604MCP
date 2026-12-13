# P5-15 虚拟机只读核查

请在现有隔离环境用已有权限查看 Portal、Designer 或历史应用记录。当前缺少两个可用于更新预查的样本，尚未确认本机故障。不要创建、修改、解除冻结、切换 ROR、变更权限、调用写入事件或打开图像外链。

1. SPCViolations 在原连接抽取的前 10 条内没有合适样本。只读核实是否有名称不以 CDX-C6-MODEL- 开头、未锁定且未冻结的违例定义。不要改名或移用隔离测试记录。若存在历史记录，请确认基础定义能否不带 spcViolationParams 创建，以及只改 Notes 是否保留参数。请区分建模定义与生产越限登记。
2. isImages 在原连接没有可见样本。只读确认是否有当前 ROR 且未冻结、未锁定的外部图像。核对 AuthenticationType 为 20，Status 为 1 或 2，Identifier 非空，UploadFile 和 IsAttachment 为 false，XShareURN 为空。若有既有审计记录，检查只修改描述或备注是否保留文件引用和原版本。不要下载文件。
3. 对上述两个实体以及 SPCChartDefGroups，如历史请求可查，请核实按实例 ID 的 PUT 是否保留未提交的子表与引用。工具按 Swagger 必填声明从已核实的目标补入原 name 及图像 revision。仅凭页面显示不足以证明请求体的具体内容。

请按实体返回是否有符合条件的样本、证据来源、历史请求使用的身份字段名、关联内容是否保留和未知项。不要返回实际名称、ID、地址、文件、凭据或请求原文。找不到样本时无需补造。原项目可用 scripts/validate_modeling_p5_15.py 复查。
