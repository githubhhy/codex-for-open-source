"""Small deterministic fixed-point DSP kernels. No recorded audio or device data."""
import argparse
import csv
from pathlib import Path
import random

from .assembler import assemble
from .engine import Simulation
from .golden import signed


def init(values):
    return ".dm0 0," + ",".join(map(str, values))


def filter_kernel(samples, feedback):
    # Direct form I. Coefficients are Q12, including signed feedback terms.
    coeff = [1024, 2048, 1024, 1024, -512] if feedback else [512, -1024, 2048, 1536, 512]
    src = [init(samples)] + [f".reg r{i+1},{v}" for i,v in enumerate(coeff)]
    expected = []
    for i in range(len(samples)):
        taps = []
        for j, c in enumerate(coeff):
            bank = int(feedback and j >= 3)
            k = i-j if not bank else i-(j-2)
            if k >= 0:
                taps.append(c * (expected[k] if bank else samples[k]))
                src += [f"ld r6,dm{bank}({k})", f"{'mul' if j == 0 else 'mac'} acr0,r6,r{j+1}"]
        src += ["nop", "nop", "postop.s13 acr1,acr0", "nop", "nop",
                "move.s7 r7,acr1", "nop", f"st dm1({i}),r7"]
        expected.append(sum(taps)//4096)
    return src, expected


def agc(samples):
    # Peak detector with asymmetric attack/release and bounded Q8 gain.
    src = [init(samples), "set r1,256", "set r2,-32", "set r3,8"]
    expected, gain = [], 256
    for i,x in enumerate(samples):
        src += [f"ld r4,dm0({i})", "abs r5,r4", "cmp r5,12000",
                "addn.slt r1,r1,r2", "addn.sge r1,r1,r3", "max r1,r1,64", "min r1,r1,512",
                "mul acr0,r1,r4", "nop", "nop", "move.s7 r6,acr0", "nop", "nop",
                "asr r6,r6,8", f"st dm1({i}),r6"]
        gain = min(512,max(64,gain+(-32 if abs(x)>12000 else 8)))
        expected.append((gain*x)//256)
    return src, expected


def fft4(src, base, out, inverse):
    # Radix 2. Even/odd sums and differences go to R8..R15.
    for j in range(4):
        src += [f"add r{8+j},r{base+j},r{base+j+4}",
                f"sub r{12+j},r{base+j},r{base+j+4}"]
    for k in range(4):
        for lane in (0,1):
            if k % 2:
                a, b = 12+lane, 15-lane
                negate = (k == 3) ^ bool(lane) ^ inverse
            else:
                a, b = 8+lane, 10+lane
                negate = k == 2
            dst = out+2*k+lane
            src.append(f"{'sub' if negate else 'add'} r{dst},r{a},r{b}")
            if inverse:
                src.append(f"asr r{dst},r{dst},2")


def transform(samples, inverse):
    src, expected = [init(samples)], []
    for start in range(0,len(samples),8):
        src.extend(f"ld r{j},dm0({start+j})" for j in range(8))
        fft4(src, 0, 16, inverse)
        src.extend(f"st dm1({start+j}),r{16+j}" for j in range(8))
        # Direct DFT with exact Gaussian-integer roots, independent of the FFT layout.
        x = [complex(samples[start+j], samples[start+j+1]) for j in range(0,8,2)]
        for k in range(4):
            root = (1j if inverse else -1j)**k
            s = sum(v*root**j for j,v in enumerate(x))
            expected.extend(int(t)//(4 if inverse else 1) for t in (s.real, s.imag))
    return src, expected


def wola(samples):
    # Half-overlap, rectangular analysis and triangular synthesis [1,3,3,1]/4.
    # The FFT/IFFT pair implements an identity spectral filter.
    src = [init([0,0]+samples+[0,0]), "set r24,0", "set r25,0"]
    for start in range(0,len(samples)+2,2):
        for i in range(4):
            src.extend([f"ld r{2*i},dm0({start+i})", f"set r{2*i+1},0"])
        fft4(src, 0, 16, False)
        fft4(src, 16, 0, True)
        for r in (2,4):
            src += [f"add r26,r{r},r{r}", f"add r{r},r{r},r26"]
        if start:
            src += ["add r28,r0,r24", "add r29,r2,r25", "asr r28,r28,2", "asr r29,r29,2",
                    f"st dm1({start-2}),r28", f"st dm1({start-1}),r29"]
        src += ["add r24,r4,0", "add r25,r6,0"]
    return src, samples


def complex_multiply(samples):
    src, expected = [init(samples)], []
    for i in range(0,len(samples),4):
        a,b,c,d = samples[i:i+4]
        expected += [a*c-b*d,a*d+b*c]
        src.extend(f"ld r{j},dm0({i+j})" for j in range(4))
        src += ["mul acr0,r0,r2", "mdm acr0,r1,r3", "mul acr1,r0,r3", "mac acr1,r1,r2",
                "nop","nop","move.s7 r4,acr0","move.s7 r5,acr1","nop",
                f"st dm1({i//2}),r4", f"st dm1({i//2+1}),r5"]
    return src, expected


def cases():
    rng = random.Random(5501)
    values = [0,1,-1,32767,-32768,12000,-12001,0]+[rng.randint(-30000,30000) for _ in range(56)]
    yield "FIR", filter_kernel(values, False)
    yield "Biquad", filter_kernel(values, True)
    yield "FFT4", transform(values, False)
    yield "IFFT4", transform(values, True)
    yield "complex", complex_multiply([x//32 for x in values])
    yield "AGC", agc(values)
    yield "WOLA4", wola(values[:24])


def verify(report=None):
    rows, failures = [], []
    with Simulation(assemble("nop"), "compare") as sim:
        for name,(lines, expected) in cases():
            program = assemble("\n".join(lines))
            sim.reset(program)
            writes = [(addr,signed(int(v,16))) for frame in sim.run(2000)
                      for bank,addr,write,v in frame.accesses if bank == 1 and write]
            if not sim.reason or [addr for addr,_ in writes] != list(range(len(expected))):
                raise RuntimeError(f"{name} 未结束或 DM1 写入序列异常")
            for (i,actual), want in zip(writes,expected):
                rows.append((name,i,want,actual,actual-want))
                if actual != want and name not in failures:
                    failures.append(name)
                    print(f"{name}[{i}] 预期 {want} 实际 {actual}")
            print(name, len(program.words), len(expected), "FAIL" if name in failures else "PASS")
    if report:
        with report.open("w",encoding="ascii",newline="") as out:
            writer = csv.writer(out, lineterminator="\n")
            writer.writerow(["kernel","index","expected","observed","error_lsb"])
            writer.writerows(rows)
    if failures:
        raise RuntimeError("存在 DSP 差异 " + ", ".join(failures))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", type=Path)
    verify(parser.parse_args().report)
