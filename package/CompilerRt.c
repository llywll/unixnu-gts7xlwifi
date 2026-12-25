// SPDX-License-Identifier: BSD-2-Clause-Patent
// The compiler-rt helper clang emits for a 128-bit unsigned division. package/T970Audio.cpp scales
// between nanoseconds and the ADSP counter through a 128-bit intermediate, so the kernel link asks
// for __udivti3; XNU's libkern has the 64-bit helpers only. Restoring division: shifts, compares and
// subtracts, so this cannot call itself, needs no tables, and is exact for every input pair.
typedef unsigned __int128 u128;

u128 __udivti3(u128 dividend, u128 divisor);

u128 __udivti3(u128 dividend, u128 divisor)
{
	u128 quotient = 0, remainder = 0;
	for (int bit = 127; bit >= 0; --bit) {
		remainder = (remainder << 1) | ((dividend >> bit) & 1);
		if (remainder >= divisor) {
			remainder -= divisor;
			quotient |= (u128)1 << bit;
		}
	}
	return quotient;
}
