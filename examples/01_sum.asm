; 双路访存 · 从 DM0 取数，向 DM1 写累计和
.dm0 0, 3, 5, -2, 10
set ar2, 0
set ar3, 0
set r0, 0
set r1, 4

loop:
    ld  r2, dm0(ar2++)
    add r0, r0, r2
    st  dm1(ar3++), r0
    add r1, r1, #-1
    jmp.ne loop

; 应得到 3、8、6、16
ld r4, dm1(3)

