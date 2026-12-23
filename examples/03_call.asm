; 子程序 · 栈位于 DM1[0x100]
set sp, 0x100
set r1, -9
call square
move.s7 r2, acr0
nop
st dm0(0), r2
jmp end

square:
    mul acr0, r1, r1
    ret

end:
    nop
; R2 = 81，SP 恢复为 0x100

