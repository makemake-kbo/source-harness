// libcurl-gnutls.so.4 compatibility shim.
//
// The shipped engine.so links libcurl-gnutls.so.4 and wants the
// CURL_GNUTLS_3 symbol version; nixpkgs' curl only provides libcurl.so.4
// (CURL_OPENSSL_4). This tiny library carries the old version tag and
// forwards every call to the real libcurl by name.
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stddef.h>

static void *real_sym(const char *n) {
    static void *h;
    if (!h) h = dlopen("libcurl.so.4", RTLD_NOW | RTLD_GLOBAL);
    return h ? dlsym(h, n) : NULL;
}

#define RESOLVE(type, name) \
    static type f; if (!f) f = (type)real_sym(name)

typedef void *(*init_fn)(void);
typedef long (*setopt_fn)(void *, long, void *);
typedef long (*perform_fn)(void *);
typedef long (*getinfo_fn)(void *, long, void *);
typedef void (*cleanup_fn)(void *);
typedef long (*ginit_fn)(long);
typedef void (*gcleanup_fn)(void);

void *curl_easy_init(void) { RESOLVE(init_fn, "curl_easy_init"); return f ? f() : NULL; }

// curl_easy_setopt is variadic but always takes exactly one argument
// (long, pointer or curl_off_t); on x86-64 all three travel in the same
// integer register, so forwarding it as a pointer is exact.
long curl_easy_setopt(void *c, long o, ...) {
    RESOLVE(setopt_fn, "curl_easy_setopt");
    if (!f) return 0;
    __builtin_va_list ap; __builtin_va_start(ap, o);
    void *arg = __builtin_va_arg(ap, void *);
    __builtin_va_end(ap);
    return f(c, o, arg);
}
long curl_easy_perform(void *c) { RESOLVE(perform_fn, "curl_easy_perform"); return f ? f(c) : 7; }
long curl_easy_getinfo(void *c, long i, void *p) { RESOLVE(getinfo_fn, "curl_easy_getinfo"); return f ? f(c, i, p) : 7; }
void curl_easy_cleanup(void *c) { RESOLVE(cleanup_fn, "curl_easy_cleanup"); if (f) f(c); }
long curl_global_init(long flags) { RESOLVE(ginit_fn, "curl_global_init"); return f ? f(flags) : 0; }
void curl_global_cleanup(void) { RESOLVE(gcleanup_fn, "curl_global_cleanup"); if (f) f(); }
