; 模拟器示例。INT0 为低电平触发，INT1 为高优先级下降沿触发。
; 正常写回时 R6 = 1+...+32 = 528，R7 = 77。R0、R1 分别记录服务次数。
jmp main
.org 0x03
addn r0,r0,1
nop
nop
nop
nop
nop
nop
nop
reti

.org 0x13
addn r1,r1,1
reti

.org 0x80
main:
set sp,0xff
set int_priority,0x804
set int_en,0x9800
nop
nop
sleep
addn r6,r6,1
addn r6,r6,2
addn r6,r6,3
addn r6,r6,4
addn r6,r6,5
addn r6,r6,6
addn r6,r6,7
addn r6,r6,8
addn r6,r6,9
addn r6,r6,10
addn r6,r6,11
addn r6,r6,12
addn r6,r6,13
addn r6,r6,14
addn r6,r6,15
addn r6,r6,16
addn r6,r6,17
addn r6,r6,18
addn r6,r6,19
addn r6,r6,20
addn r6,r6,21
addn r6,r6,22
addn r6,r6,23
addn r6,r6,24
addn r6,r6,25
addn r6,r6,26
addn r6,r6,27
addn r6,r6,28
addn r6,r6,29
addn r6,r6,30
addn r6,r6,31
addn r6,r6,32
set r7,77
park: jmp park
