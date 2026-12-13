# P5-14 虚拟机只读核查

请在原隔离环境使用已有权限查看 Opcenter Portal、Designer 元数据或既有审计记录。本轮没有已确认的本机故障，目的是补齐样本证据。不要新建数据、删除、升版、调整角色或配置、下载文件、访问图像外链或发送邮件。

1. 查找 DocumentViewers、EMailDistributions、EmailGroups、isImages 已有样本。分别记录是否可见、是否冻结或锁定、是否有直接引用。若界面有记录但接口无样本，记录两端是否同一环境、员工和组织，无法确认请写未知。
2. 对已有外部图像，核对 AuthenticationType 是否为 20、Status 是否为 1 或 2、Identifier 是否非空、IsAttachment 和 UploadFile 是否均为 false、XShareURN 是否为空。有既存两版时，根据历史记录核查仅改描述或备注升版是否保留 Identifier、FileName、FileLocation、FileVersion 和原 ROR。仅凭两版字段相同不能证明默认继承。
3. 若已知其他模块引用上述对象，请只提供模块、关系字段及是否阻止删除。PortalMenuDefinitions 已有阻断，保留原样。不要为测试清理引用。

按实体返回可见性、字段条件是否符合、证据来源、是否存在历史继承证据、未知项。不要返回真实名称、ID、路径、地址、凭据、图像或邮件内容。找不到样本时直接记录缺样，由原工作区运行 scripts/validate_modeling_p5_14.py 复查。
