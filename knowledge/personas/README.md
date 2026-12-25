# 特定群 / 特定人物专属人设与记忆目录（personas）

本目录用于存放后续通过聊天记录蒸馏出的「分群 / 分人」专属记忆与表达习惯，例如：
- `personas/group_<群标识>.md`：该群的常见黑话、话题禁区、成员关系与典型幽默节奏
- `personas/dm_<联系人标识>.md`：与该联系人的关系定位、称呼习惯、过往约定与说话分寸

导入方式示例（独立命名空间防串台）：
```bash
./hermes-wx kb ingest ./knowledge/personas/group_friends.md --collection persona_friends
```
