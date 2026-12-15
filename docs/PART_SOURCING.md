# BOM 选型与替代料复核 / Offline BOM screening

本地开发版。只需 Python，读取 JSON 后在进程内计算。没有联网询价、打开 EDA、桌面操作、修改原工程或下单步骤。

```sh
multisim-mcp capabilities --sourcing examples/sourcing-v1.json --json
```

MCP 连接已提供 `lookup_component_mapping` 时，把[同一份 JSON](../examples/sourcing-v1.json) 作为唯一参数 `sourcing` 的值。原有 `part_number`、`backend`、`target_version` 调用保持独立。按需模式下可搜“采购”或“替代料”。只需摘要时保持默认，追查淘汰原因时加 `"detail": true`。

如需对 TI 双运放换料方案运行真实模型仿真，请使用[双运放换料验证](DUAL_OPAMP_VERIFICATION.md)。该入口单独检查原厂模型、执行直流与交流扫描并复测副本。

## 如何理解结果

示例用 10 块板、每板 5 个位号和 45 美元元件预算。U1 要求 3.3 V、至少 150 mA。U2 要求至少 12 位、每秒 2000 次转换。四种组合中，选用 TLV73333PDBVR 和 ADS1015IDGSR 的组合为 43.76 美元。保留原稳压器要 45.69 美元。ADS1115IDGSR 虽有 16 位，其最高转换速率 860 SPS 低于要求。见 [TI ADS1015](https://www.ti.com/lit/ds/symlink/ads1015.pdf) 与 [TI ADS1115](https://www.ti.com/lit/ds/symlink/ads1115.pdf)。

- `screened` 表示在已提供限值和可用报价下找到了组合。先按总价，再按替换数、料号排序。未判定组合仍可能更便宜。
- `rejected` 表示每种组合至少有一项确定冲突。只要已知行的小计超预算，即可拒绝该组合。
- `unresolved` 表示没有通过项，且至少有一种组合缺少决定性证据。缺报价不会按零元计算。无通过项时，摘要只显示对应类别的首个例子。详情包含分位号的检查结果、各类别示例、数据来源和引脚。
- 命令成功完成计算返回 0。调用方须检查 `status`。参数或文件错误返回 2。
- 本例仅覆盖列出的五个器件。外围件、税费、运费、PCB、打样和装配费用均未计入。目录中的电源额定值仅用于初筛，需按实际负载复核压差、散热、稳定性、电感、纹波与布板。ADC 还需核对多路复用、输入范围和寄存器。MOSFET 的额定值带有测试条件，不能外推低栅压表现。

## 接入实际报价

移除示例的 `example_prices` 和历史 `as_of`，传入本地报价。以下是虚构的格式示例。

```json
{
  "boards": 8,
  "currency": "CNY",
  "require_stock": true,
  "items": [
    {"ref":"U1","mpn":"TLV73333PDBVR","limits":{"iout_max_ma":{"min":150},"vout_v":{"min":3.3,"max":3.3}}}
  ],
  "quotes": {
    "TLV73333PDBVR": {
      "source":"fixture-01","dated":"2026-12-15","currency":"CNY",
      "stock":20,"moq":10,"multiple":5,"tiers":[[1,"1.20"],[10,"0.90"]]
    }
  }
}
```

`boards` 默认为 1。同一料号的多个位号先合并，再按最低起订量和订货倍数向上取整，套用达到的最高数量档。每个料号接收一份报价，超量抢低价、跨币种换算、多供方拆单均不在本次求解范围。默认按本机日期审核，报价有效期 `max_age_days` 默认 30 天。历史日期适合回放。过期、未来日期、币种不同或无适用价格档均为未判定。用户报价优先，失效也不会退回示例价。

[目录](../mcp_server/multisim_mcp/compatibility/sourcing-v1.json) 逐项记录原厂数据手册版本、引脚、额定值、注意事项和 DigiKey 美元剪切带价格链接。示例日期为采集公开页面摘要之日，网页数据可能更早，不提供库存证明。默认关闭示例价。真实复核时请使用供应商报价、料号、有效期和可供数量。

## 约束、焊盘和模型

1. 每个位号填原厂完整大写料号 `mpn` 和可选 `alternates`。最多 48 个位号，每项最多 7 个备选，全表最多 4096 种组合。只搜索显式列出的料号。
2. `limits` 以目录的 `ratings` 字段为准。每个范围包含 `min` 或 `max`，边界可取。例如电源输入 4.8 至 5.2 V 要求器件的最低额定输入不高于 4.8 V，最高额定输入不低于 5.2 V。固定输出还应单独约束 `vout_v`。未填写约束、查不到的参数和目录外料号列为未判定。
3. 比较原料与备选料的类别、封装代号及完整引脚功能。可另传 `pins` 对照板上焊盘，如 `{"1":"G","2":"S","3":"D"}`。漏填焊盘为未判定，错位为拒绝。TPS62162DSGR 的裸焊盘用 `EP`，对应 `AGND_PAD`。未提供板上信息时只比对目录。未检查实际焊盘几何、原理图网名或 PCB 连通性。
4. `models[料号]` 接受 `source`（name、uri、sha256、license）、`text`（原始 UTF-8 模型文本）和 `terminals`（按端口顺序排列的焊盘号字符串）。只支持单个、单行、端口名与目录完全对应的 .SUBCKT 声明，最多 65536 字符。例如端口 D G S 对应 ["3","1","2"]。启用 `require_model` 可要求每个选中料号通过此检查。校验内容摘要、声明来源、许可标签和端口顺序，不读取 URI、执行模型或审核许可证。只在有权传输模型的本地环境使用此项。
5. 新目录不会自动扩大 `run_ac_sweep` 的原生运放白名单。原生模型可用性、仿真、ERC/DRC、替代批准及采购放行仍需分别核验。

## 低压器件工况初筛

运行 `multisim-mcp capabilities --sourcing examples/part-operating.json --json`，或向原 MCP 入口传入[工况示例](../examples/part-operating.json)。原有 `limits` 保留，`operating` 只增加检查，设置 `detail=true` 查看每个料号的判断。三个示例位号是独立的额定条件检查，不能推断它们在同一电源轨上。当前没有运行这三类器件的原厂动态模型，始终返回 `simulation_verified=false`。

- **LDO**　[TLV73333PDBVR](https://www.ti.com/lit/ds/symlink/tlv733p.pdf) 与 [TLV75533PDBVR](https://www.ti.com/lit/ds/symlink/tlv755p.pdf) 分别采用 300 mA、500 mA 额定负载下 −40 至 85 °C 的 220 mV、215 mV 最大压差作保守筛选。按最低输入减标称输出核算余量。按最高输入与标称输出的差乘负载电流估算负载耗散，不含地电流。输入的结温与耗散上限是外部条件，本工具没有解热平衡、纹波或稳定性。
- **N 沟道 MOSFET**　[2N7002,215](https://assets.nexperia.com/documents/data-sheet/2N7002.pdf) 要求漏源峰值有正余量，漏源电压适用结温为 25–150 °C。仅在 10 V 栅驱和 25 °C 焊点温度下判断 300 mA 电流限值。3.3 V 驱动或其他焊点温度列为未判定。这里不把另一测试电流下的导通电阻代入损耗计算，不核准安全工作区。
- **ADC**　[ADS1015](https://www.ti.com/lit/ds/symlink/ads1015.pdf) 与 [ADS1115](https://www.ti.com/lit/ds/symlink/ads1115.pdf) 核对单端输入、电源、可选 PGA 正满量程、通道数和合计转换率。单端输入范围须保持在 GND 与 VDD 之间并低于正满量程。LSB 按双极性编码计算。请将下冲和过冲计入信号边界。多路复用的合计转换率没有扣除切换和总线开销，不代表同步采样或已验证有效吞吐量。

## English quick reference

Pass the [example request](../examples/sourcing-v1.json) as the sole `sourcing` argument of `lookup_component_mapping` or use the CLI above. Set `detail` to inspect pins, rejected candidates and sources. Bounds apply to published ratings. The solver aggregates repeated MPNs, rounds orders for MOQ and multiples, and ranks feasible combinations by total cost then substitution count. `screened` covers only declared limits. `rejected` means every combination conflicts with at least one known requirement. `unresolved` means evidence is incomplete and no combination passed.

Remove `example_prices` and the replay date for purchasing work. Provide dated local quotes keyed by MPN, and enable `require_stock` to require availability. Historical examples include no stock, freight or tax. Optional model checks cover the UTF-8 digest, declared origin, license label and named subcircuit terminals only. No simulation or purchasing authorization is implied.
