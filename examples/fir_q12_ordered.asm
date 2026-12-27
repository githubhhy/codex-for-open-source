; 与 fir_q12.asm 对照。用一次计数步长赋值隔开 MOVE 和 ST。
; 四轮累加得到 -9728，算术右移 12 位得到 -3。
.dm0 0, 7, -4, 3, -9
.dm1 0, 2048, 1024, -512, 2048

set stp0, 1
set stp1, 1
set r6, 4
clr acr0
rep 2, r6
    dblld r1, dm0(ar0++), r2, dm1(ar1++)
    mac acr0, r1, r2

postop.s13 acr1, acr0
move.s7 r3, acr1
set r7, 1
st dm1(8), r3
cmp r3, 0
addn.sgt r4, r4, r7
addn.sle r5, r5, r7
