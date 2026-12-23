; ALU 溢出和饱和对照
.reg r1, 0x7fffff
set r2, 1
add r3, r1, r2
move r4, fl0
adds r5, r1, r2
move r6, fl0

; R3 = 0x800000，R5 = 0x7fffff
st dm0(0), r3
st dm1(0), r5

