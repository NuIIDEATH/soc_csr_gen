# soc Address Map Summary

| Hierarchy | Instance | Type | StartAddr | EndAddr | ActualSize | WindowSize | Utilization | Source | Desc |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `u_vision` | `u_vision` | `vision` | `0x40000000` | `0x40000FFF` | `0x800` | `0x1000` | 50.0% | `vision.xlsx` | Image processing |
| `u_access` | `u_access` | `access_demo` | `0x40001000` | `0x40001FFF` | `0x4C` | `0x1000` | 1.9% | `access_demo.xlsx` | Field access examples |
| `u_channels` | `u_channels` | `channels` | `0x40002000` | `0x40002FFF` | `0x204` | `0x1000` | 12.6% | `channels.xlsx` | Channel control |
| `future` | `future` | `RSVD` | `0x40003000` | `0x40003FFF` | `0x1000` | `0x1000` | 100.0% | `-` | Reserved for future expansion |
| `u_periph` | `u_periph` | `peripherals` | `0x40004000` | `0x40007FFF` | `0x3048` | `0x4000` | 75.4% | `peripherals.xlsx` | Peripheral subsystem |
| `u_periph.u_uart[2]` | `u_uart` | `uart` | `0x40004000` | `0x40005FFF` | `0x10` | `0x2000` | 0.2% | `uart.rdl` | Two UART instances |
| `u_periph.u_gpio` | `u_gpio` | `gpio_a5f8d6__gpio_a5f8d6` | `0x40006000` | `0x40006FFF` | `0x4` | `0x1000` | 0.1% | `gpio.xml` | LED control |
| `u_periph.u_timer` | `u_timer` | `timer_pkg__timer_block__apb` | `0x40007000` | `0x40007FFF` | `0x48` | `0x1000` | 1.8% | `ral/files.f` | Dual-channel timer |
| `sram` | `sram` | `MEM` | `0x40008000` | `0x4000FFFF` | `0x8000` | `0x8000` | 100.0% | `-` | On-chip SRAM |
