; 与 writeback_hazard.asm 相同的 12 条指令。把 MOVE 提前一拍。
.reg r1,9
.reg r2,7
.reg r5,23
.dm0 0,33
.dm1 0,44

mul acr0,r1,r2
nop
nop
nop
move.s7 r3,acr0
nop
dblld r4,dm0(ar0),r5,dm1(ar1)
addn r6,r5,1
nop
nop
nop
addn r7,r5,1
