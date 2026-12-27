; 与 irq_resources.asm 计算相同，分成四段各八轮，增加 15 个程序字。
; INT0 在第 30、70、110、150 拍触发，旧报告用 --schedule --irq-guard --irq-deadline 34 --limit 260。
.dm0 0,10,2
.dm1 0,20,4
.reg r8,8
jmp main
.org 3
addn r0,r0,1
reti

.org 128
main: set sp,255
set int_priority,5
set int_en,0x9000
set ar1,1
set stp1,1
set r27,1
set r26,0
addn r6,r6,1
addn r6,r6,2
addn r6,r6,3
addn r6,r6,4
addn r6,r6,5
addn r6,r6,6
addn r6,r6,7
addn r6,r6,8

butterfly.s7 4,4
addn r6,r6,9
addn r6,r6,10
addn r6,r6,11   ; 此处的立即数会影响蝶形的 DM1 写地址
addn r6,r6,12
addn r6,r6,13
ld r1,dm0(0)
ld r2,dm0(1)
ld r3,dm1(0)
ld r4,dm1(1)

rep 4,r8
addn r6,r6,14
addn r6,r6,15
addn r6,r6,16
addn r6,r6,17

rep 4,r8
addn r6,r6,14
addn r6,r6,15
addn r6,r6,16
addn r6,r6,17

rep 4,r8
addn r6,r6,14
addn r6,r6,15
addn r6,r6,16
addn r6,r6,17

rep 4,r8
addn r6,r6,14
addn r6,r6,15
addn r6,r6,16
addn r6,r6,17

set r7,77
park: jmp park
