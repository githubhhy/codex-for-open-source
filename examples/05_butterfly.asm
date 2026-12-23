; 复数蝶形 · 上支 10 + 20i，下支 2 + 4i
.dm0 0, 10, 2
.dm1 0, 20, 4
set ar1, 1
set stp1, 1
set r27, 1         ; W 的实部
set r26, 0         ; W 的虚部
nop

butterfly.s7 4, 4
nop
nop
nop
nop
nop
nop
; DM0[0..1] = 12, 8
; DM1[0..1] = 24, 16

