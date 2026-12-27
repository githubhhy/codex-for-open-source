; 两个载入目标都与长运算的目标不同，仍会争用写回端口。
; 原样执行时 R5 未写回，仍为 23。R6 用转发值算出 45，R7 读到旧值算出 24。
.reg r1,9
.reg r2,7
.reg r5,23
.dm0 0,33
.dm1 0,44

mul acr0,r1,r2
nop
nop
nop
nop
move.s7 r3,acr0
dblld r4,dm0(ar0),r5,dm1(ar1)
addn r6,r5,1
nop
nop
nop
addn r7,r5,1
