// SPDX-License-Identifier: GPL-2.0-only
/*
 * Minimal static /init for the QEMU boot test (scripts/verify/preflight.py).
 * No libc: raw aarch64 syscalls only, so it builds with any clang.
 *
 * Prints  PERIDOT-PREFLIGHT-INIT-OK <nonce>   as soon as userspace runs,
 * a few  PF-FEATURE key=value  lines read from /proc and /sys,
 * then    PERIDOT-PREFLIGHT-DONE <nonce>      and powers the VM off.
 * <nonce> comes from the kernel command line (pfnonce=...), so a stale log
 * can never be mistaken for this run.
 */
typedef unsigned long ul;

static long sc(long n, long a, long b, long c, long d, long e)
{
	register long x8 __asm__("x8") = n;
	register long x0 __asm__("x0") = a;
	register long x1 __asm__("x1") = b;
	register long x2 __asm__("x2") = c;
	register long x3 __asm__("x3") = d;
	register long x4 __asm__("x4") = e;
	__asm__ volatile("svc #0" : "+r"(x0) : "r"(x8), "r"(x1), "r"(x2), "r"(x3), "r"(x4) : "memory");
	return x0;
}

static ul slen(const char *s) { ul n = 0; while (s[n]) n++; return n; }
static void out(const char *s) { sc(64, 1, (long)s, (long)slen(s), 0, 0); }

static void feature_file(const char *key, const char *path)
{
	char buf[256];
	long fd = sc(56, -100, (long)path, 0, 0, 0);
	long n = 0, i;

	out("PF-FEATURE "); out(key); out("=");
	if (fd < 0) { out("<unreadable>\n"); return; }
	n = sc(63, fd, (long)buf, sizeof(buf) - 1, 0, 0);
	sc(57, fd, 0, 0, 0, 0);
	if (n < 0) n = 0;
	for (i = 0; i < n; i++)
		if (buf[i] == '\n') buf[i] = ' ';
	while (n > 0 && buf[n - 1] == ' ') n--;
	buf[n] = 0;
	out(buf); out("\n");
}

void cmain(ul *sp)
{
	ul argc = sp[0];
	char **envp = (char **)(sp + 1 + argc + 1);
	const char *nonce = "<none>";
	long fd;
	int i;

	for (i = 0; envp[i]; i++) {
		const char *e = envp[i], *k = "pfnonce=";
		int j = 0;
		while (k[j] && e[j] == k[j]) j++;
		if (!k[j]) nonce = e + j;
	}
	out("\nPERIDOT-PREFLIGHT-INIT-OK "); out(nonce); out("\n");

	sc(40, (long)"proc", (long)"/proc", (long)"proc", 0, 0);
	sc(40, (long)"sysfs", (long)"/sys", (long)"sysfs", 0, 0);

	feature_file("tcp_default", "/proc/sys/net/ipv4/tcp_congestion_control");
	feature_file("tcp_available", "/proc/sys/net/ipv4/tcp_available_congestion_control");
	feature_file("damon_reclaim_enabled", "/sys/module/damon_reclaim/parameters/enabled");
	fd = sc(56, -100, (long)"/proc/config.gz", 0, 0, 0);
	out(fd >= 0 ? "PF-FEATURE config_gz=present\n" : "PF-FEATURE config_gz=missing\n");
	if (fd >= 0) sc(57, fd, 0, 0, 0, 0);

	/* ADIOS must be offered but not active; then select it once so its init
	 * path runs (under kCFI) on a real request queue. */
	feature_file("iosched_before", "/sys/block/loop0/queue/scheduler");
	fd = sc(56, -100, (long)"/sys/block/loop0/queue/scheduler", 1 /* O_WRONLY */, 0, 0);
	if (fd >= 0) {
		long w = sc(64, fd, (long)"adios", 5, 0, 0);
		sc(57, fd, 0, 0, 0, 0);
		out(w == 5 ? "PF-FEATURE iosched_select=ok\n" : "PF-FEATURE iosched_select=refused\n");
	} else {
		out("PF-FEATURE iosched_select=<unwritable>\n");
	}
	feature_file("iosched_after", "/sys/block/loop0/queue/scheduler");

	out("PERIDOT-PREFLIGHT-DONE "); out(nonce); out("\n");
	sc(81, 0, 0, 0, 0, 0);                                   /* sync */
	sc(142, 0xfee1dead, 672274793, 0x4321fedc, 0, 0);        /* reboot(POWER_OFF) */
	for (;;) sc(101, (long)(ul[]){ 3600, 0 }, 0, 0, 0, 0);   /* nanosleep */
}

__asm__(".text\n.global _start\n_start:\n\tmov x29, #0\n\tmov x30, #0\n\tmov x0, sp\n\tbl cmain\n");
