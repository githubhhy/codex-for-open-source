; python -B -X utf8 asip.py examples/irq_dispatch.asm --irq INT0@32x1 --limit 100
; INT0 唤醒后从硬件栈返回，再通过计算得到的地址调用子程序。
; 三处 MOVE 后的读取可能使用旧值，最后一处跨越 CALL 的延迟槽。旧报告需显式加 --schedule。
.reg r1,9
.reg r2,7
.reg r4,base
jmp main

.org 0x03
move.s7 r0,acr0
addn r0,r0,1
reti

.org 0x80
main: set sp,256
set int_priority,5
set int_en,0x9000
mul acr0,r1,r2
addn r5,r4,1
nop
nop
nop
move.s7 r3,acr0
addn r6,r3,2
sleep
addn r6,r6,3
addn r6,r6,4
resume: addn r6,r6,5
call.d3 r5
nop
nop
move.s7 r2,acr0
back: addn r6,r6,6
jmp park
base: nop
target: addn r7,r2,7
ret
park: jmp park
