; INT0@18x1 打断蝶形，或 INT0@30x1、INT0@37x1、INT0@50x1 打断长循环。
; 旧报告加 --schedule --irq-guard --limit 260 对照。保护结果 R1…4 = 12、8、24、16，R6 = 2075。
.dm0 0,10,2
.dm1 0,20,4
.reg r8,32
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
set r7,77
park: jmp park
