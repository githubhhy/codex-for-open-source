; 分别用 INT0@18x1 和 INT0@21x1 触发跳转、REP 重叠。
; 复现旧报告加 --schedule --irq-guard --limit 115，对照相同引脚下的两次运行。
; 预期 R6 = (5+...+15) + 5*(16+17+18) + 19 = 384，R7 = 77。
.reg r4,25
.reg r8,5
.reg r9,256
.dm0 255,main,loop
jmp main

.org 3
addn r0,r0,1
call outer
addn r0,r0,2
reti

.org 32
outer: addn r1,r1,3
call inner
addn r1,r1,4
ret
inner: ld r3,dm0(256)
addn r2,r2,5
ret

.org 128
main: set sp,255
set int_priority,5
set int_en,0x9000
ld r5,dm0(r9)
move r4,acr0
addn r4,r4,1
addn r6,r6,5
addn r6,r6,6
addn r6,r6,7
addn r6,r6,8
addn r6,r6,9
addn r6,r6,10
addn r6,r6,11
addn r6,r6,12
jmp.d3 r5
addn r6,r6,13
addn r6,r6,14
addn r6,r6,15
addn r6,r6,100
addn r6,r6,200
addn r6,r6,300
loop: rep 3,r8
addn r6,r6,16
addn r6,r6,17
addn r6,r6,18
addn r6,r6,19
set r7,77
park: jmp park
