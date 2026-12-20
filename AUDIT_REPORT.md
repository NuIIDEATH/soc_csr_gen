# csr_gen 全目录代码审计报告

审计日期 2026-12-20　｜　项目版本 0.1.0　｜　范围为当前工作区快照

## 结论与处置顺序

**建议暂缓发布标准安装包，也暂缓将本版本的地址汇总和中断接线直接用于硬件集成。** 已复现校验成功但地址错误、导入丢字段、缓存沿用旧地址、示例连线不能编译、普通 wheel 无法构建。尤其需要注意，`lint --strict` 只能拦截已产生的诊断，无法发现静默误译。

| 级别 | 数量 | 判定与建议 |
|---|---:|---|
| 高 | 17 | 可能写错文件、静默改变寄存器模型、造成交付缺失或阻断发布。优先修复，重建受影响产物 |
| 中 | 24 | 特定输入导致错误、漏检、误报、异常退出或输出不可复用。补回归后再开放对应场景 |
| 低 | 8 | 文档、诊断精度、工程维护和条件性风险。纳入后续版本 |
| 合计 | **49** | 按根因或同一修复点合并计数。测试缺口、工具告警和未定因现象另列，不重复计数 |

建议先阻止非法与失败任务落盘（H01、H02、M17），再统一地址预算和 RAL 语义（H03–H04、H08–H15），随后核验硬件接口、后端产物与 wheel（H05–H07、H16–H17）。对已交付项目，优先用空输出目录重新生成，并与既有地址表、独立寄存器规格和硬件端口逐项比对。

### 范围与证据

- 清点并审阅 `src/csr_gen` 下 18 个 Python 文件（7,858 行）、1 份访问映射、3 个 Jinja 模板，以及 `tests` 下 11 个测试文件（2,639 行）。这 33 个文件合计 10,654 行。另检查 `pyproject.toml`、`.gitignore`、`README.md`，以 `csr_gen.md` v1.0 为本地需求基准。下文省略源码路径前缀 `src/csr_gen/`。
- 工作区的 `.git` 没有可用仓库元数据，无法标注提交号或审计历史版本。`.venv` 用于运行本项目和核对实际产物，未逐行审计第三方依赖。缓存、字节码、Zone.Identifier 等非项目代码不计入。此次仅交付报告，验证样例、生成物与打包对照实验均在临时目录。
- **实测**表示有本地输入与输出、编译器结果或构建结果。**静查**表示依据代码路径推断，未执行破坏性、极端资源消耗或外部客户端行为。部分条目同时写出实测现象和推断边界。没有进行硬件时序仿真、UVM 仿真、全版本兼容矩阵、联网依赖漏洞扫描或 Excel/WPS 图形界面验收。本报告列出本轮识别的全部问题，无法证明不存在其他缺陷。

## 一、高优先级问题

### H01　Map 校验失败后仍按非法模块名写文件

**实测 + 静查** · `map_parser.py:66–74,266`，`map_runner.py:146–160,425–436,692–710`

`@module=bad-name` 触发 E002，`doc` 返回 1，但已生成 `rdl/bad-name.rdl`。解析器保留原值，递归函数未检查本地错误或模块名注册失败就拼接路径写盘。路径形式的非法名称可能使落点超出预期目录，重复模块也可能覆盖已经生成的同名文件。仅验证了临时目录中的普通非法名称。

**修复与验收**　模块名错误时停止该节点的输出，检查规范化后的目标确实位于输出根目录内。先收集诊断再提交产物。对顶层、子 Map、同名冲突都断言错误后文件树无变化。

### H02　`init` 无提示覆盖已有工作簿

**实测** · `cli.py:47–57`，`template_gen.py:117–119,281,291–293,370`

把含有 CTRL 的工作簿复制到临时目录，再对同一路径执行 `init --type block`，命令成功，原寄存器消失，再次 lint 只报 W004。两个模板生成器均直接调用 `save(out)`，也未约束输出扩展名。

**修复与验收**　默认拒绝已有目标，提供显式覆盖选项，先写临时文件再替换。校验扩展名并测试失败时原文件内容不变。

### H03　父窗口无法包住子窗口时仍报告成功

**实测** · `map_runner.py:483–558,569–623,643–665`，`emitter.py:169–175`

叶 Block 只有 4 字节，子 Map 给它 0x100 字节，父 Map 给子 Map 4 字节，并在 0x4 放另一个 MEM。`lint --strict` 和 `doc` 均返回 0。实际 CSV 如下。

| Hierarchy | StartAddr | EndAddr | ActualSize | WindowSize |
|---|---|---|---|---|
| u_child | 0x00 | 0x03 | 0x4 | 0x4 |
| u_child.u_leaf | 0x00 | 0xFF | 0x4 | 0x100 |
| other | 0x04 | 0x07 | 0x4 | 0x4 |

每层只比较直接兄弟，向上返回的跨度只计实际节点，末尾预留空间丢失。另测 Block 尾部接 256 字节 `RSVD(gap)` 也可装进 4 字节窗口。测试夹具中 IP-XACT `addressBlock` 声明 `range=0x100`、仅含一个 32 位寄存器时也出现同样的预算差异。后两类是否必须保留声明范围，应在接口契约中明确。

**修复与验收**　分别保存真实节点大小和声明保留跨度。递归验证子窗口完全落入父窗口及每个数组步长内，汇总时保留两种尺寸。上述三层 Excel 用例应在子窗口或父挂载行报 E403，且给出挂载链。

### H04　乱序 Map 中空基址跳到了历史最高地址之后

**实测** · `map_parser.py:184–201`，规范第 4.5 节

连续三个大小为 4 的 MEM，基址依次为 `0x100`、`0`、空。按上一行末尾应落在 `0x4`，实际 CSV 和 RDL 均为 `0x104`，无告警。`max(cursor, base_addr + window_size)` 混淆了上一行末尾与全局最高地址。

**修复与验收**　分别维护上一行末尾与全局跨度，空基址只取前者。倒序、跳回低地址、显式留洞和重叠都要覆盖。

### H05　中断 STAT 接线引用不存在的硬件输出

**实测** · `expander.py:306–317,381–397,463–475`，`runner.py:141–143`，`tests/test_block_pipeline.py:65–70`

自带示例生成的接线读取 `hwif_out.IRQ_TOP_RAW.frame_done.value` 和 `line_done.value`。对应 RAW 的 `hw=w`，实际输出报告仅有 `hwif_out.IRQ_TOP_RAW.intr`。把提示与生成的 SV 包一起检查，Verilator 明确报两个成员不存在。放入 `CH[2]` 寄存器文件后，提示连 `CH` 层级与下标也缺失，且只生成一组接线。

**修复与验收**　先明确各事件 RAW 值如何从硬件接口对外可见，再按真实导出类型和实例路径生成提示。无法提供逐位值时给出明确诊断。不能用聚合 `intr` 代替逐位状态。测试应在包含真实类型的 SV 模块中编译全部提示，覆盖嵌套、数组和自定义后缀。

### H06　`!key` 取消后，复位、枚举、奇偶校验仍生效

**实测** · `expander.py:68–123,599–640`，`validator.py:204–254`，`emitter.py:97–108`，`templates/block.rdl.j2:11–15`

开启 `@parity=true`，RW 字段填写 Reset、行内枚举及 `!reset;!encode;!paritycheck`，生成成功。RDL 仍有 `reset = 0x0` 和 `encode`，RTL 仍为该字段生成 parity 存储和比较。原因是删除字典键后又由结构字段补回，且删除局部配置不能关闭继承的全局默认。`!reset;field:reset=1` 还会被先赋值后统一取消，最终保留原 Reset 0。

**修复与验收**　按输入顺序归一化前缀，区分未指定、显式赋值、显式取消。对继承布尔属性发射有效的局部否定。与强制复位策略冲突时明确报错。验收以编译后的有效属性和 RTL 为准。

### H07　错误 Kind 可被无提示转换为另一种硬件

**实测** · `syntax.py:88–101,125–147`，`block_parser.py:529–533,709–713,746–757,1016–1019`

Block 使用 `SUBMAP` 并提供普通字段时，解析器走到默认 REG 分支，生成普通寄存器。`REGFILE(externl)` 拼写错误也能通过，结果是内部寄存器文件。参数清洗还把 `INTR(raw,,en)` 当作合法输入。误拼可能改变硬件归属或接口。

**修复与验收**　Block 和 Map 各有明确 Kind 白名单，按 Kind 校验参数集合、个数和空项。末尾禁止兜底转换。以上输入必须定位到 A 列并停止生成。

### H08　RAL 的 SV 常量运算产生错误地址

**实测** · `importers/ral_importer.py:237–330,1043–1063`

`add_reg` 偏移写 `8'shFC + 8`，`lint --strict` 无诊断，导入 RDL 为 `0x104`。同一表达式交给 Verilator 常量折叠得到 `4`。另测 `-3/2`，导入器返回 -2，Verilator 返回 -1。转换时丢弃字面量宽度、有符号标记和类型转换，除法直接使用 Python 向下取整。

**修复与验收**　采用有 SV 类型、位宽和符号信息的常量求值；无法准确求值时中止该映射并告警。以独立 SV 编译器结果覆盖符号扩展、截位、负除法、余数和移位。

### H09　`foreach` 丢失数组索引范围，重排了寄存器

**实测** · `importers/ral_importer.py:514–523,716–736,780–785`

`reg_t ch[4:5]` 以 `foreach(ch[i])`、`i*4` 挂载，预期偏移 0x10、0x14。结果为 `ch[2] @ 0x0 += 0x4`，无诊断。代码只存长度，从零按正向遍历，降序和非零起点均失去原索引语义。

**修复与验收**　维度保留左右界和方向，先按 SV 下标求地址，确认等价后折叠。覆盖 `[4:5]`、`[5:4]`、二维数组及非等差偏移。

### H10　RAL 不同 package 的同名类互相覆盖，实例参数未应用

**实测** · `importers/ral_importer.py:549–576,758–785,974–988,1148–1162`

`pa::reg_t` 和 `pb::reg_t` 的字段宽度分别为 8、16。明确声明 `pa::reg_t rg` 却得到 `flag[15:0]`。另一用例类默认 `W=8`、实例 `reg_t #(16) rg`，仍生成 `flag[7:0]`。两者均返回 0。符号表按短类名覆盖，成员解析丢弃包限定与参数实参。

**修复与验收**　按限定名和参数特化建立类型身份，隔离包级常量。交换包声明顺序不得改变结果，同一类的不同特化需同时正确生成。

### H11　RAL 多 Map 选择可能静默切到另一张表

**实测** · `importers/ral_importer.py:1002–1019,1216–1222,1244–1253`

先创建 apb，显式指定 `default_map = apb`，再创建 axi。两个 map 的同一寄存器偏移分别为 0 和 0x20，未指定 TopName 时得到 0x20。另一用例 `sub.view_map` 指向子块 apb，偏移 0x40，实际使用默认表的 0。`emit_sub_block` 在解析别名前就回退到默认表。

**修复与验收**　分开跟踪显式默认表和推导值，先解析别名再选择、缓存。显式不存在的子表报 E502。覆盖默认表在中途赋值、链式别名和同一子块多视图。

### H12　辅助调用、合法空白及跨层继承会丢掉映射或字段

**实测** · `importers/ral_importer.py:66,690–742,829–849,990–1031`，规范第 8.3 节

主 `build()` 注册 a0，再调用 `setup()` 注册 a1，结果只有 a0，严格模式仍通过。第二条直接改写成 `default_map . add_reg(a1, 16)` 也被漏掉。另测三层继承，父类无 build，子类调用 `super.build()`，祖父类字段消失。代码将 AST 再转为字符串匹配，未识别的调用直接返回，向上查找只走一级。

**修复与验收**　按 AST 调用节点识别方法，沿继承链找最近实现。支持范围外的调用按规范产生 W503、带行号和网页说明。用实例列表、字段位段与严格模式退出码验收。

### H13　RAL 访问权限变宽或不可访问字段被标为可读

**实测 + 静查** · `importers/ral_importer.py:379–407,1056–1066,1182–1203,1229–1232`，`tests/test_ral_importer.py:139–151`

`add_mem(ram, 0, "RO")` 对 RW 内存收紧权限，输出仍是 `sw=rw`。未知字段策略 `CUSTOM` 也无警告落为 RW。`NOACCESS` 或权限交集为空时，发射器显式替换成 `sw=r; hw=na`，必要时还补零。现有测试接受这种替换，和规范第 8.3 节的权限表冲突。影响由 Map 生成的文档和模型，不能据此判断实体硬件已开放访问。

**修复与验收**　对寄存器和内存分别求权限交集，按有效权限生成类型。无法无损表达时显式诊断或采用保留占位，测试应校验导出视图，不只比对内部映射表。

### H14　RAL 忽略寻址单位和未映射标志

**实测** · `importers/ral_importer.py:1002–1010,1034–1070,1287–1292`

`create_map(..., 4, UVM_LITTLE_ENDIAN, 0)` 采用 4 字节字寻址，偏移 4 被原样写成字节地址 0x4，按该单位应为 0x10。`add_reg(a1, 16, "RW", 1)` 设置 unmapped 后仍生成 `a1 @ 0x10`。创建 map 时只记录名称，挂载时也只取前几个参数。

**修复与验收**　保存 map 的地址单位、总线宽度和映射状态，统一换算为字节。单独约定外部重定位时基址的处理。不可表达的前门访问需报告，避免生成虚假地址。

### H15　RAL 缓存可能复用旧地址，甚至跳过缺失文件

**实测 + 静查** · `importers/ral_importer.py:1298–1310,1355–1383,1405–1409,1518–1557`

- 以宏指定 include 文件，将被包含文件中的偏移从 4 改为 32，原输出目录再次 `doc` 仍为 0x4，空目录为 0x20。元数据只含主文件，依赖扫描仅识别直接双引号路径。
- 对有效 `.f` 先生成缓存，再追加一条不存在的 SV 文件。`lint` 报 E405，相同输入对原目录 `doc` 返回 0。键计算跳过缺失文件，命中后早于文件存在性校验返回。
- `["A","BC"]` 和 `["AB","C"]` 两组宏的键相同，直接拼接未区分边界。键未包含转换器版本，读取时只检查缓存 RDL 存在，未验证内容和位置。

**修复与验收**　查缓存前验证所有文件，记录实际预处理依赖、文件列表、带边界的参数、搜索次序和版本。缓存限定在本目录，校验产物内容并原子更新。强制比较同一输入冷、热缓存的地址、诊断与退出码。

### H16　示例 IP-XACT 输出丢失整块存储器

**实测，后端限制** · `runner.py:201–215`，`map_runner.py:860–870`，`template_gen.py:271`

README 的全目标生成返回 0，后端 W_PEAKRDL 明确提示丢弃 `demo_isp.GAMMA_LUT`。XML 中无该节点。将原 XLSX 和导出 XML 分别作为子模块重新挂载，实际大小分别为 `0x800` 和 `0xC0`。单独 MEM 的对照样例能保留。此处有警告，但依赖退出码或只检查文件存在的流水线会接受不完整模型。

**修复与验收**　导出前识别不支持的层级，对丢节点提供失败策略和清单，文档说明兼容范围。将导出前后的寄存器、存储器、偏移、宽度与跨度做结构化对比。

### H17　标准 wheel 构建被重复打包阻断

**实测** · `pyproject.toml:35–40`

Hatchling 1.33.0 在原配置的临时副本执行 `python -m hatchling build -t wheel`，返回 1，报告 `csr_gen/templates/addr_summary.md.j2` 第二次加入归档。`packages` 已收集资源，`force-include` 再次添加。同一副本仅去掉第 38–40 行后构建成功，检查 wheel 包含 3 个模板与 `data/access_map.yaml`。本地可编辑环境可以运行，未覆盖普通打包路径。

**修复与验收**　消除重复收集，在干净环境构建并安装 wheel，从源码目录之外运行 init、lint、gen、doc。

## 二、中优先级问题

### Block 解析、布局与发射

| 编号 | 位置 | 触发条件及影响 | 修复与回归重点 |
|---|---|---|---|
| M01 | `validator.py:413–424,512–524` | **实测**　32 位 `ARR[2]+=16` 后接自动定位的 CTRL，前端按 `(N-1)×stride+size` 算出 0x14。编译器保留到 0x1F，报告重叠，`lint --strict` 为 0，`gen` 为 2。REGFILE 数组同样复现 | 显式步长按后端 `N×stride` 预算，连同外部对齐一起更新。后继 CTRL 应在 0x20 |
| M02 | `validator.py:406–444,511–546`，`expander.py:270–275` | **实测**　32 位 `ARR[2]+=5`、偏移 1 的内部 REGFILE 都通过前端，RTL 导出失败。INTR 未填 Offset 且 `stride=5` 时第二个寄存器被对齐到 8，生成成功，实际步长改变 | 校验步长和层级绝对地址对齐。显式步长与必要对齐冲突时拒绝，避免自动改写 |
| M03 | `block_parser.py:952–1003`，`expander.py:212–246,277–290,377–379` | **实测**　INTR2 首行同时写事件和 `reg:regwidth=64`，组宽度未在计算步长前生效，RAW、EN 被放在 0 和 4，生成时重叠。写 24 也绕过前端宽度检查 | 先从首行及续行统一归并组属性，再展开和校验。两种首行写法应得到相同的 0、8 |
| M04 | `validator.py:446–472`，`emitter.py:176–191` | **实测**　`RAM[1]` 为 32 位，J 列 `mem:mementries=4`，下一寄存器被放在 4，实际内存占 16 字节，gen 报重叠。`memwidth` 同样有两个来源 | 在布局前统一解析最终深度和宽度，校验正整数。能影响布局但不能静态求值的表达式要明确诊断 |
| M05 | `validator.py:100–120,406–410`，`emitter.py:199–204` | **实测**　显式 `regwidth=16;accesswidth=32` 被无提示改为 16/16。自动推导 64 位且指定 `accesswidth=16` 时 W101 和布局按 32，RDL 仍是 16。普通 32 位后接 64 位宽寄存器时按访问宽度放在 4，与规范第 4.5 节按寄存器宽度对齐存在差异 | 区分显式与继承值，冲突时诊断。让布局、W101 和发射读取同一有效宽度，明确自动对齐和显式对齐规则 |
| M06 | `validator.py:183–235,708–732`，`emitter.py:97–108` | **实测**　1 位字段 G 为 0、J 为 `reset=2`，lint 无告警，gen 才报溢出。G 空而 J 指定 `reset=1` 时却报缺失。枚举引用与 `encode` 也分开处理 | 按规范优先级校验最终有效值。若要求 G 列始终必填，需明示并对 J 覆写另行检查、定位 |
| M07 | `expander.py:611–638`，`validator.py:56–57,618–682` | **实测**　`W:ghost` 配 `!wbuffer_trigger` 仍报 E301。取消 `!buffer_writes` 可残留触发绑定。`W:ARR[9]` 对长度 2 的数组、`W:arst_n[1]` 对标量都通过 lint，gen 才失败 | 只校验最终生效的缓冲和触发器，保留下标，验证维数、边界、类型和极性 |
| M08 | `block_parser.py:1016–1047`，`validator.py:67–72`，`expander.py:138–155` | **实测**　EXT_REG 在 H 列写 Shadow 会报 E105，改在 J 写 `buffer_reads;buffer_writes` 则可生成两种属性。`INTR(raw,halten,haltmask)` 无静态错误，但编译器拒绝同时指定两个属性 | 在宏和属性合并后统一校验外部寄存器限制、互斥中断组合，补等价输入测试 |
| M09 | `block_parser.py:604–623`，`validator.py:687–706,740–748` | **实测**　有默认复位时新增 `field_reset;activehigh;sync` 并被字段引用，lint 成功，编译报同层只能有一个 field_reset。只写 field_reset 还会漏掉极性错误 | 建立含默认信号的复位约束检查，区分默认复位与显式引用，报告冲突双方坐标 |
| M10 | `emitter.py:169–175` | **实测**　`RSVD(gap)` 的 K 列填两行普通文字，仅第一行前有 `//`。下一行被当作 RDL，编译失败，定位还落在前一字段 | 将所有换行形式归一并逐行注释，补 gap 自身的源码标记。含中文多行说明的表应可编译 |
| M11 | `syntax.py:104–109`，`runner.py:175–188` | **实测**　`@module=module` 通过 lint 和 gen，产生 `module module (`，Verilator 在第 4 行报语法错。另测大写 R 被前端禁用，而直接 RDL 能编译，现有测试有意采用更严格的大小写规则 | 按目标语言校验或转义关键字，首先防止无效 SV 作为成功结果交付。文档明确前端额外限制 |
| M12 | `block_parser.py:433–471`，`expander.py:75–98`，`emitter.py:101–104` | **实测 + 静查**　有效 REG 后仅 J 列有 `reg:regwidth=64` 的续行被静默跳过。`field:regwidth=64` 被静默过滤。`mem:`、`rf:` 在 REG 上还会被去掉前缀后投给寄存器 | 无所属字段时识别可支持的寄存器属性，否则给出明确诊断。对跨作用域前缀报错，避免无提示重定向 |

### Map、第三方导入和输出管理

| 编号 | 位置 | 触发条件及影响 | 修复与回归重点 |
|---|---|---|---|
| M13 | `map_runner.py:30–31,78–80,287–304` | **实测**　合法 RDL 中 `desc = "addrmap example {"` 被认作末个顶层，自动选择失败。仅通过 include 引入顶层时，即使明确指定也报 E502，直接编译同文件成功 | 用预处理后的编译器定义表选取可见顶层，排除字符串、嵌套定义与未激活分支 |
| M14 | `map_runner.py:193–202,351–379,715–736`，`importers/ral_importer.py:1355,1511–1516` | **实测**　同一文件先按实际类型、再按矛盾 SourceType 挂载时，第二次直接命中缓存并成功。同一 RAL 根类分别以空 TopName 和显式类名挂载，生成两个物理文件导致类型重复声明 | 校验解析器类型并纳入准备键，按解析后的真实源、顶层和视图注册编译身份。交换挂载顺序应得到相同结果 |
| M15 | `importers/ral_importer.py:47–62,1385–1410` | **实测**　使用 stub 已定义的 `uvm_object_utils` 宏仍报 unknown macro。stub 和用户文件分别预处理。本工具导出的 RAL 在没有 `uvm_macros.svh` 时回导也报 E502 | 在每个编译单元注入受支持的预定义，明确头文件依赖和真实 UVM 库的优先级。无库环境验证常见宏及自生成文件回导 |
| M16 | `importers/ral_importer.py:76–84,1244–1268,1276–1293,1511`，`map_runner.py:393–396` | **实测**　SV 顶层类名 `level` 生成 `addrmap level`，编译失败。字段和实例虽有转义逻辑，顶层类型声明与引用没有使用该逻辑 | 为类型和实例提供一套合法名称映射，顶层、嵌套、选择 map 和挂载点共用。测试保留字及转换后重名 |
| M17 | `runner.py:133–153,175–215`，`map_runner.py:425–436,820–870` | **实测 + 静查**　同模块先生成含 STAT 的版本，再删掉中断重跑，旧 `_integration_hints.txt` 仍存在。编译前已经覆盖 RDL，后端失败会留下跨版本混合文件。`doc --targets summary` 也向正式 rdl 目录写中间产物 | 分阶段暂存，成功后按模块清单替换，只清理本工具所属的过期文件。验证失败回滚和连续两次成功生成 |
| M18 | `map_runner.py:287–324,325–379,683–705,835–846` | **实测 + 静查**　挂载手写 RDL 时正式 `rdl/` 只有引用它的 Map，RAL 转换结果位于缓存，IP-XACT 依赖内存中的注册。单独复制 `rdl/` 无法复建完整工程，与规范第 8.4 节交付预期有差距 | 输出依赖清单、编译顺序、include 路径和必要资源。对需要导入器的源明确重建方式，在新目录验证 |
| M19 | `map_runner.py:625–656` | **实测**　挂载四个 4 字节叶块 `u[2][2]`，窗口 256 字节，汇总变成 `u[4]`、实际大小 0x100、利用率 100%。后端总跨度含步长填充，四个子块自身共 16 字节。表中丢失维度，无法区分有效占用与跨度 | 保留原维度，并明确区分地址跨度、有效字节和预留窗口。跨层表格使用一致的数组层级记法 |
| M20 | `importers/ipxact_importer.py:98–152` | **实测 + 静查**　单 memoryMap 内唯一 addressBlock 名为 ab0，TopName 填 ab0 时得到 E502。只有 addressBlock 的输入也无回退路径。显式匹配多个同名 memoryMap 时只取首个 | 按规范第 8.3 节补单 addressBlock 解析，或明示支持范围。显式重名应列出候选并拒绝歧义 |

### 输入、运行稳定性与诊断

| 编号 | 位置 | 触发条件及影响 | 修复与回归重点 |
|---|---|---|---|
| M21 | `loader.py:89–102`，`runner.py:133–143`，`map_runner.py:287–288,683–684,735–738`，`importers/ral_importer.py:198–234,1338–1356` | **实测**　合法 ZIP 但无工作簿清单时抛 KeyError，嵌套 `-f` 缺文件抛 FileNotFoundError，输出目录指向已有文件时抛 NotADirectoryError。请求 JSON 仍会得到 traceback，进程返回 1 | 在工作簿、文件列表、文本解码、目录创建和写入边界捕获具体异常。按输入格式、I/O、后端错误分别映射退出码并保留挂载链 |
| M22 | `cli.py:31–43,119–159`，规范第 9 节 | **实测**　`gen ... --err-if-bad-addr a --diag-format json` 走 Click 默认异常，返回 2、输出 Usage 文本。非法 targets 却按约定返回 3 和 JSON，自动化无法统一分类 | 在 CLI 入口统一处理参数异常、输出格式和退出码。覆盖非法布尔、缺参数、未知选项及错误枚举 |
| M23 | `map_runner.py:709–750`，`diagnostics.py:205–264,311–325`，`emitter.py:94–110,193–208`，`importers/ral_importer.py:549–575` | **实测**　同一 Map 同时缺文件和窗口重叠时只报 E405，漏 E404。J 列错拼属性定位到 D 列，数组地址冲突也定位到 D。include 内声明的 RAL 类标成主文件路径配子文件行号。回溯标记不保存列名 | 独立可执行的结构检查先完成，再短路依赖编译的部分。按属性、实例和枚举项记录来源，使用真实源管理器文件名。断言行、列、列名、原值和挂载链 |
| M24 | `loader.py:91–92,119–130,260–280`，`map_runner.py:569–665,761–785`，`importers/ral_importer.py:258–272,699–736,863–868` | **静查**　工作簿双份加载、展开合并区域并逐行访问。Map lint 即使不导出汇总也枚举子 Map 数组并保留每行。RAL 只限制单个 for，foreach、嵌套总量、位宽和移位无统一预算。较大合法输入可能耗尽内存或长时间无响应 | 为输入和累计展开量提供可配置预算。lint 按结构复用检查，汇总可流式写出，位宽与移位先检查范围。用小预算测试可控失败，未运行资源耗尽试验 |

## 三、低优先级问题和使用限制

| 编号 | 位置 | 证据、影响与建议 |
|---|---|---|
| L01 | `loader.py:215–249,259–279` | **实测**　L 列重复 Desc 被提示忽略，但 L12 未缓存公式仍触发 E005。标准范围内把 F 改名 Author，仅警告后继续按 Access 解释。区分实际数据列与仅用于提示的扩展列，明确必需表头缺失策略 |
| L02 | `template_gen.py:186–225,331–338` | **实测工作簿结构 + 静查**　下拉项设置了 stop 或 information，但读回 `showErrorMessage=False`。G 列必填公式只针对 ENUM，缺少 RW 等 required 提醒，Map 没有 A 列缺 Kind 提醒。显式启用提示，按访问策略生成规则，跨客户端验收 |
| L03 | `syntax.py:82–83,183–243,261–289,321–353`，`loader.py:73–80` | **实测**　`[0`、`0]` 被接受，`W:a;W:b` 只留 b，`sw=` 到编译才失败。`4'h1F` 用于 8 位字段时只报 W103，仍发射 0x1F。`parse_size("9007199254740993.0")` 少 1 字节。另测数值型 64 位复位在写入 XLSX 时已舍入，读回无提示。收紧语法与字面量宽度，大小采用精确十进制，建议宽数值填十六进制文本 |
| L04 | `config.py:64–73`，`tests/test_cli.py:78–103` | **实测**　覆盖文件根值为 `[]`、`false`、`0` 时，`or {}` 使其通过映射检查，实际沿用默认配置。仅允许空文件按明示策略处理，其他非映射根应失败。现有测试定义 RW_MY 却未在表格使用，应验证其实际生效 |
| L05 | `diagnostics.py:205–216,235–264,270–284`，`map_runner.py:183–200` | **实测 + 静查**　源名 `a%7C.xlsx` 往返变为 `a\|.xlsx`，共享子树只保留第一次挂载路径。坐标查找逐个线性扫描，原始绝对路径同时写入交付 RDL。采用可逆编码或独立映射表，分离定义与挂载位置，优先使用项目相对路径 |
| L06 | `map_runner.py:47–52,627–640,846–851`，`templates/addr_summary.md.j2:5–6` | **实测输出 + 条件性风险**　Desc 为 `+1+1` 时 CSV 仍含该原文，某些表格客户端可能按表达式处理。Markdown 描述仅处理部分符号。未在 GUI 执行。面向外部表格提供纯文本导出选项，明确是否允许富文本并按目标格式转义 |
| L07 | `README.md:22–34`，`template_gen.py:357–363`，`block_parser.py:46–60`，`runner.py:30–46`，`.gitignore` | **实测 + 静查**　快速上手生成的 Map 依赖未创建的两份子表，接着 lint 得到两个 E405。规范列出 ahb-flat，但本环境后端无对应类，前端报 E001。规范与忽略规则使用 `.csr_gen_cache`，实际默认 `<out>/.cache`。提供可跑通的成套示例，统一支持清单和缓存约定 |
| L08 | `block_parser.py:136`，`validator.py:319`，`expander.py:126`，`cli.py:85–102`，`map_runner.py:146–151,203–226` | **工具测量 + 静查**　额外启用 Ruff C901 有 36 处超过阈值 10，前三项复杂度为 133、73、51。Map lint 顶表、递归 XLSX 子 Map 会重复加载，地址重叠检查对每项扫描全部已放置项。按 Kind 和校验阶段拆分，传递已加载 SheetData，用排序区间检查并保持诊断顺序 |

## 四、验证记录与测试缺口

### 环境与结果

Python 3.12.16，openpyxl 3.1.5，Pydantic 2.14.4，systemrdl-compiler 1.33.0，peakrdl-regblock 1.3.1，peakrdl-ipxact 3.5.0，pyslang 12.2.0，pytest 9.2.0，Ruff 0.17.8，Verilator 5.054，GCC 16.2.1。构建使用本机已有的 Hatchling 1.33.0，未联网变更依赖。

| 验证 | 结果及边界 |
|---|---|
| `.venv/bin/python -m pytest -p no:cacheprovider` | 首轮 50 通过，第二轮 49 通过、1 失败。最后用三个独立临时目录连续复跑，依次为 49/50、50/50、50/50。失败项与 XLSX 校验异常有关，见下文 |
| `.venv/bin/ruff check src tests --no-cache` | 项目配置规则通过。单独启用 C901 的结果列在 L08，未计为 36 个独立缺陷 |
| 模板、CLI 和生成 | 自带 Block 示例六个目标均生成文件，IP-XACT 有丢失节点警告。简单 Block 遍历现有 13 种 CPUIF，RTL 导出均返回 0，仅验证生成阶段 |
| `gcc -std=c11 -fsyntax-only -x c` | 示例 C 头文件语法检查通过，未验证所有尺寸、打包布局和所有目标平台 |
| `verilator --lint-only demo/rtl/demo_isp_pkg.sv demo/rtl/demo_isp.sv` | 单独检查示例 RTL 返回 1，原因是 31 条警告，其中 MULTIDRIVEN 27、CMPCONST 3、WIDTHEXPAND 1。分字段写同一结构体可能触发工具告警，未由此断定存在 27 个真实多驱动。H05 的接线检查另有确定的成员解析错误 |
| wheel 构建 | 原配置失败。仅在临时副本移除重复打包项后成功，未改项目配置 |

**间歇性 XLSX 校验异常，根因待定。** 两次常规失败分别出现在 `tests/test_cli.py` 和 `tests/test_map_and_ipxact_edges.py`，报 `Bad CRC-32`，涉及 `xl/theme/theme1.xml` 或 `xl/worksheets/sheet1.xml`。保留的 CLI 失败样本经 `unzip -t` 检查正常，同文件随后连续 5 次 lint 成功。另做 150 轮独立 openpyxl 简单工作簿读写均通过。附加的标准库 trace 实验中有 8 项失败，随后工具尝试将 Jinja 模板当作 Python 编译而中止，未取得可靠覆盖率。建议 CI 留存失败文件、校验值和运行环境，交叉验证不同 Python 与压缩库版本，保留 CRC 检查。现有证据不足以把该现象归因于本项目，未列入 49 项。

### 建议补齐的回归测试

| 现有测试位置 | 缺口与验收条件 |
|---|---|
| `tests/test_block_pipeline.py:11–70`、`test_block_features_matrix.py:65–98,241–329` | 检查语法、片段和存在性，未把接线放进真实端口类型校验。增加示例与嵌套下标的完整编译，逐字段验证复位、parity、Shadow 及 CPU 接口 |
| `tests/test_map_pipeline.py:197–290`、`test_map_and_ipxact_edges.py:49–81,167–222` | 覆盖实际超限，但未覆盖子窗口大于父窗口而真实节点很小的情况。用独立期望表比对每行起止地址、层级与预留跨度，加入 XML 导出回读 |
| `tests/test_ral_importer.py:13–40,136–151`、`test_ral_edges.py:249–346,349–427` | 许多用例从被测的 UVM_ACCESS_MAP 同时生成输入和期望，难以发现表自身错误。单独维护规范样本，加入包重名、参数特化、辅助函数、非零数组起点、别名、宏 include 变化与冷/热缓存一致性 |
| `tests/test_template_and_defaults.py`、`test_loader_and_parser_edges.py`、`test_syntax.py` | 除命名区域与颜色外，验证错误提示开关和按策略必填。补齐超范围列、缺失内部 XML、错误括号、宽数值、取消属性和空赋值 |
| `tests/test_cli.py`、`test_diagnostics.py` | 对每类退出码同时验证 stdout JSON、stderr、原始单元格与挂载链。单测参数覆盖是否真正改变生成结果。增加打包、失败回滚、已有文件保护和干净安装验证 |

## 五、可直接运行的复现步骤

在项目根目录执行。以下两段使用现有虚拟环境、测试助手和临时目录，已在本次审计中运行。第一段结束时自动清理，第二段在系统临时目录保留示例以便查看。它们用于显示当前结果，修复后应把预期转换为自动断言。

### 复现 H03、M01、H15

当前输出依次为父子窗口检查均返回 0，数组偏移为 `[0, 20]` 且生成返回 2，三次 RAL 偏移为 `0x4、0x4、0x20`。正确结果应为父窗口拒绝超限，数组偏移 `[0, 32]` 且生成成功，后两次 RAL 都是 `0x20`。

```bash
PYTHONPATH=src:tests .venv/bin/python - <<'PY'
from pathlib import Path
from tempfile import TemporaryDirectory
from test_block_features_matrix import _write_rows
from test_map_pipeline import _make_map, _make_simple_block
from csr_gen.config import load_access_map
from csr_gen.diagnostics import DiagnosticBag
from csr_gen.runner import build_block_ir, run_block_gen
from csr_gen.map_runner import run_map_doc, run_map_lint

with TemporaryDirectory() as td:
    p = Path(td)
    _make_simple_block(p/"leaf.xlsx", "leaf")
    _make_map(p/"child.xlsx", "child", [
        ["SUBMAP", "u_leaf", "0", "0x100", "", "leaf.xlsx"]])
    top = _make_map(p/"parent.xlsx", "parent", [
        ["SUBMAP", "u_child", "0", "4", "", "child.xlsx"],
        ["MEM", "other", "4", "4"]])
    print("H03 lint", run_map_lint(top)[0])
    print("H03 doc", run_map_doc(top, p/"out", targets=["summary"])[0])
    csv = p/"out/parent_addr_map.csv"
    if csv.exists():
        print(csv.read_text(encoding="utf-8"))

    arr = _write_rows(p/"arr.xlsx", "arr", [
        ["REG", "", "ARR[2]+=16", "data", "0", "RW", "0"],
        ["REG", "", "CTRL", "data", "0", "RW", "0"]])
    bag = DiagnosticBag()
    ir = build_block_ir(arr, load_access_map(), bag)
    print("M01 lint", bag.format_text(color=False) or "PASS")
    if ir:
        print("M01 offsets", [i.computed_offset for i in ir.children])
    code, bag, _ = run_block_gen(arr, p/"out", targets=["rdl"])
    print("M01 gen", code, bag.format_text(color=False))

    (p/"main.sv").write_text('`define SEL "item.svh"\n`include `SEL\n')
    mp = _make_map(p/"soc.xlsx", "soc", [
        ["SUBMAP", "u", "0", "4K", "RAL", "main.sv"]])
    for offset, dest in [(4, "warm"), (32, "warm"), (32, "fresh")]:
        body = """
class reg_t extends uvm_reg;
  rand uvm_reg_field flag;
  function new(string name); super.new(name, 32, 0); endfunction
  function void build();
    flag.configure(this, 8, 0, "RW", 0, 0, 1, 1, 0);
  endfunction
endclass
class top_blk extends uvm_reg_block;
  reg_t rg;
  function void build();
    default_map = create_map("default_map", 0, 4, UVM_LITTLE_ENDIAN);
    default_map.add_reg(rg, OFFSET);
  endfunction
endclass
"""
        (p/"item.svh").write_text(body.replace("OFFSET", str(offset)))
        code, bag = run_map_doc(mp, p/dest, targets=["rdl"])
        print("H15", offset, dest, code, bag.format_text(color=False))
        for rdl in (p/dest/".cache/ral").glob("*.rdl"):
            print([s.strip() for s in rdl.read_text().splitlines() if " rg @" in s])
PY
```

### 复现 H05、H16

观察生成阶段的 GAMMA_LUT 警告、RAW 输出列表，以及最后 Verilator 报告的 `frame_done` 和 `line_done` 不存在。最后一条命令当前预期以非零退出。

```bash
(
    export PATH="$PWD/.venv/bin:$PATH"
    work=$(mktemp -d) || exit 1
    cd "$work" || exit 1
    csr_gen init demo_isp.xlsx --type block --with-examples
    csr_gen gen demo_isp.xlsx -o demo --targets rdl,rtl,html,cheader,uvm,ipxact
    grep 'hwif_out.IRQ_TOP_RAW' demo/rtl/demo_isp_hwif.rpt
    gcc -std=c11 -fsyntax-only -x c demo/cheader/demo_isp.h
    cat >hints.sv <<'SV'
module hints;
    demo_isp_pkg::demo_isp__in_t hwif_in;
    demo_isp_pkg::demo_isp__out_t hwif_out;
    `include "demo/demo_isp_integration_hints.txt"
endmodule
SV
    verilator --lint-only demo/rtl/demo_isp_pkg.sv hints.sv
)
```
