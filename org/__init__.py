"""org — L4 组织层（设计文档 v1.4：全球独有维度）。

- registry: 实体注册表（collab-v2 T0，四形态 A/B/C/D 归一化）
- locks:    写锁互斥（collab-v2 T1，文件锁与 collab/tools.sh 同目录同格式兼容）
- proxy:    法定代理（collab-v2 B 形态：主 Agent 代行锁/错误处理/对外协作）
"""
