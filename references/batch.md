# 批量整理与恢复

只把**有动作**的独立根目录列入批次。每个根沿用[清单与整理](cleanup-rules.md)的边界、保护项和依赖检查。同一项目的多个根使用相同 id，禁止重复或相互包含。只需总结或检查的项目单独处理。预览和实际操作前会在本批独立根之间复查常见 Markdown 相对链接，单份上限 1 MiB，每根合计上限 48 MiB。检查受限的文件、跨批项目、动态引用、外部程序和其他共享资料仍须另查。已登记的索引目标另受整理预检保护。

## 从预览到执行

每个选项单独通过标准输入传 JSON，不写临时清单。例中 JSON 供助手内部使用。

```sh
JSON='{"option":"A","items":[{"id":"d36","root":"/绝对路径/示例","plan":{"protect":["成果.pdf"],"actions":[{"op":"trash","src":"tmp/旧预览.png","group":"temporary","why":"已核对可从成果重建"}]}}]}'
printf '%s\n' "$JSON" | python3 -B "$S/batch.py" preview
```

核对 totals.groups、各根 groups、trash_ids、impact 和跳过项。展示项目、动作、文件数、容量、保留项和恢复范围，等待用户明确选择。只读预览不保存回执。TOKEN 是该选项的完整 preview 指纹。仅在已选 A 且范围一致时按下列步骤执行。

```sh
printf '%s\n' "$JSON" | python3 -B "$S/batch.py" prepare --answer A --expect "$TOKEN"
```

取返回的 batch 作为 BATCH。批次号取自指纹前 20 位，私有状态目录下的 `batch-<BATCH>.json` 关联各根的 id、root、run 和已选范围。重复准备返回原映射，仍须对账。清单、文件或影响发生变化时停止，重新展示变化范围，不能替换指纹沿用旧同意。

1. 用 `python3 -B "$S/batch.py" status "$BATCH"` 只读对账。按各根 run 检查移动依赖。确有归档时执行 `python3 -B "$S/batch.py" move "$BATCH" --answer A`。深度模式须完成依赖复核才加 `--reviewed`。
2. 核对移动结果、更新已选文档，再检查保留引用和保护项。确认清单无变化后，用 `python3 -B "$S/batch.py" trash "$BATCH" --answer A` 按原清理编号执行，每根独立打包。未授权的步骤直接跳过。
3. 再查 status。totals.stats 分开统计 move_done、trash_done、restored 等状态的动作、文件和字节。移入量不代表已释放空间。status、move、trash 和 restore 均可重复加 `--id d36` 筛选项目，`--progress` 输出进度。

每个根独立核验，异常不代表其他根没有成功。中断先对账，核实已授权且仍为 planned 的动作后重跑原步骤。已记录动作不会重放。遇到 pending、restoring、半包、手改、保护项变化或冲突时，暂停受影响根，按[恢复与复核](recovery.md)检查。若已恢复，不使用原批次再次清理。

## 选择性恢复与历史回执

```sh
python3 -B "$S/batch.py" restore "$BATCH" --id d36
python3 -B "$S/batch.py" restore "$BATCH" --id d36 --execute --expect "$RESTORE_TOKEN"
```

默认只恢复清理项，省略 `--id` 覆盖本批全部项目。要同时撤销归档，两步都加 `--all-actions`。先核对预览结果和恢复范围，用户明确要求恢复后才能使用本次恢复预览的 preview 指纹执行。事后再查 status。恢复不改总结或首页。精确到单个动作时使用单项目 restore.py。

已有 V1/V2 回执可用 `-` 代替批次号，输入 `{"items":[{"id":"d36","root":"/绝对路径/示例","run":"20位回执号"}]}`。只支持 status 和 restore，核对实际回执和时间，避免误选其他轮次。

```sh
python3 -B "$S/catalog.py" receipts --id d36 | python3 -B "$S/batch.py" status -
```
