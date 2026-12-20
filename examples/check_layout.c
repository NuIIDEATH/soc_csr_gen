// Compile with -Iexamples/output/vision/cheader or -Iexamples/build/vision/cheader.
#include <stddef.h>
#include "vision.h"

_Static_assert(offsetof(vision_t, CH_CFG[2]) == 0x18, "channel stride");
_Static_assert(offsetof(vision_t, PKT_CNT) == 0x40, "packet counter");
_Static_assert(offsetof(vision_t, IRQ_TOP_STAT) == 0x88, "interrupt status");
_Static_assert(offsetof(vision_t, GAMMA_LUT.mem[255]) == 0x7fc, "last LUT entry");

// Example for a driver with a mapped, little-endian, 32-bit peripheral window.
void vision_set_weight(volatile vision_t *regs, uint16_t weight)
{
    regs->CH_CFG[2] = ((uint32_t)weight << VISION__CH_CFG__WEIGHT_bp)
                      & VISION__CH_CFG__WEIGHT_bm;
}
