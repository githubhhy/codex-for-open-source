; 六路边沿触发，INT1、INT3、INT5 优先级高。R0…R5 各自记录服务次数。
; INT0@22x1 与 INT1@32x1 应形成嵌套，最终 R6=528，R7=77，SP=0xFF。
; 各入口长度相同，留出可抢占的窗口。INT2…5 用读改写清本位。
jmp main

.org 0x03
addn r0,r0,1
nop
nop
nop
nop
nop
reti

.org 0x13
addn r1,r1,1
nop
nop
nop
nop
nop
reti

.org 0x2B
addn r2,r2,1
clrb int_flag,10
nop
nop
nop
nop
reti

.org 0x33
addn r3,r3,1
clrb int_flag,9
nop
nop
nop
nop
reti

.org 0x43
addn r4,r4,1
clrb int_flag,8
nop
nop
nop
nop
reti

.org 0x53
addn r5,r5,1
clrb int_flag,7
nop
nop
nop
nop
reti

.org 0x80
main:
set sp,0xFF
set int_priority,0x0A85
set int_en,0x9F80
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
