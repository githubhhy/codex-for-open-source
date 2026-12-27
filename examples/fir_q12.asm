; 四抽头 FIR 的一个输出点。DM0 由新到旧，DM1 存放 Q12 系数。
; (7×2048 - 4×1024 - 3×512 - 9×2048) / 4096 = -2.375
; 算术右移 12 位向下取整得到 -3。R4 统计负输出，R5 统计非负输出。
.dm0 0, 7, -4, 3, -9
.dm1 0, 2048, 1024, -512, 2048
.reg r7, 1

set stp0, 1
set stp1, 1
set r6, 4
clr acr0
rep 2, r6
    dblld r1, dm0(ar0++), r2, dm1(ar1++)
    mac acr0, r1, r2

postop.s13 acr1, acr0
move.s7 r3, acr1
st dm1(8), r3          ; 故意保留原顺序。此时存入旧值 0，稍后 R3 才写回 -3
cmp r3, 0              ; 此指令计算 0 - R3，结果为正表示 R3 为负
addn.sgt r4, r4, r7
addn.sle r5, r5, r7
