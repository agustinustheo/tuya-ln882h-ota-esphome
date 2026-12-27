#include <stdlib.h>
#include <stdint.h>
void *ty_adapt_malloc(uint32_t size) { return malloc(size); }
void ty_adapt_free(void *ptr) { free(ptr); }
