// SPDX-License-Identifier: GPL-2.0-only
/* Deliberately broken init for the checker's own tests: it exits at once,
 * which makes the kernel panic ("Attempted to kill init"). The preflight
 * QEMU stage must report FAIL for it. */
__asm__(".text\n.global _start\n_start:\n\tmov x8, #93\n\tmov x0, #1\n\tsvc #0\n");
