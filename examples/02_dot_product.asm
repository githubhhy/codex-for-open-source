; 点积 · 4×7 + 5×8 + 6×9 = 122
.dm0 0, 4, 5, 6
.dm1 0, 7, 8, 9

set stp0, 1
set stp1, 1
set r5, 3
clr acr0

; 重复接下来的两条指令
rep 2, r5
    dblld r1, dm0(ar0++), r2, dm1(ar1++)
    mac acr0, r1, r2

; 左移 24 位后取高字，即原低字
move.s7 r3, acr0
nop                     ; 避开 MOVE_3 紧接 ST 的数据相关
st dm1(8), r3

