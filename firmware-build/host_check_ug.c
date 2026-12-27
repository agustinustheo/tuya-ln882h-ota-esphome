/* Host-side replica of stock LN882H Tuya OTA checks, using the vendor's own
 * xz decoder from tuya/TuyaOpen-ln882h (tuya_bootloader/boot/src/xz_lib).
 * It mirrors tkl_ota.c __ota_download_precheck/tkl_ota_start_notify and
 * tuya_boot_ota.c __bl_ota_header_check/__bl_ota_data_check/__bl_do_xz_ota.
 * No device interaction. */
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "xz.h"

#define OTA_SPACE_SIZE (1024u * 672u)
#define APP_ADDR 0x7000u
#define APP_SIZE (1024u * 1100u)
#define APP_OFFSET 256u

struct ota_header {
    uint32_t magic;
    uint8_t  header_length;
    uint8_t  ota_type;
    char     ota_dest[14];
    uint32_t ota_file_len;
    uint32_t ota_file_verify_length;
    char     raw_data_version[12];
    uint32_t raw_data_len;
    uint32_t raw_data_verify_length;
    uint32_t header_sum;
} __attribute__((packed));

static uint32_t bsum(const uint8_t *p, size_t n) {
    uint32_t s = 0;
    for (size_t i = 0; i < n; i++) s += p[i];
    return s;
}

int main(int argc, char **argv) {
    if (argc != 3) { fprintf(stderr, "usage: %s ug.bin raw.bin\n", argv[0]); return 2; }
    FILE *f = fopen(argv[1], "rb");
    if (!f) { perror("ug"); return 2; }
    fseek(f, 0, SEEK_END); long flen = ftell(f); fseek(f, 0, SEEK_SET);
    uint8_t *ug = malloc((size_t)flen);
    if (fread(ug, 1, (size_t)flen, f) != (size_t)flen) { fprintf(stderr, "short read\n"); return 2; }
    fclose(f);

    FILE *r = fopen(argv[2], "rb");
    if (!r) { perror("raw"); return 2; }
    fseek(r, 0, SEEK_END); long rlen = ftell(r); fseek(r, 0, SEEK_SET);
    uint8_t *raw = malloc((size_t)rlen);
    if (fread(raw, 1, (size_t)rlen, r) != (size_t)rlen) { fprintf(stderr, "short raw read\n"); return 2; }
    fclose(r);

    if ((size_t)flen < sizeof(struct ota_header) + 512) { fprintf(stderr, "too short\n"); return 1; }
    const struct ota_header *h = (const struct ota_header *)ug;

    /* tkl_ota.c precheck */
    if (h->magic != 0x5459424c) { fprintf(stderr, "bad magic\n"); return 1; }
    if (h->header_length != sizeof(struct ota_header) || h->header_length != 52) { fprintf(stderr, "bad header_length %u\n", h->header_length); return 1; }
    if (h->ota_type != 2) { fprintf(stderr, "bad ota_type\n"); return 1; }
    if (h->ota_file_len > OTA_SPACE_SIZE) { fprintf(stderr, "ota_file_len > OTA_SPACE_SIZE\n"); return 1; }
    if (h->ota_file_len != (uint32_t)flen) { fprintf(stderr, "ota_file_len mismatch with file size\n"); return 1; }
    uint32_t pre_sum = 0;
    for (int i = 0; i < h->header_length - 4; i++) pre_sum += ug[i];
    if (pre_sum != h->header_sum) { fprintf(stderr, "header sum mismatch %x %x\n", pre_sum, h->header_sum); return 1; }

    /* tkl_ota_start_notify size check */
    if (((h->ota_file_len + 4095u) & ~4095u) > OTA_SPACE_SIZE) { fprintf(stderr, "start_notify aligned size too big\n"); return 1; }

    /* bootloader __bl_before_ota_check */
    char dest[14]; memcpy(dest, h->ota_dest, 14); dest[13] = 0;
    if (strcmp(dest, "app") != 0) { fprintf(stderr, "ota_dest is not app: '%s'\n", dest); return 1; }
    if (h->ota_file_len == 0) { fprintf(stderr, "zero ota_file_len\n"); return 1; }
    uint32_t fw_end = APP_ADDR + APP_OFFSET + h->raw_data_len;
    if (APP_ADDR + APP_SIZE < fw_end) { fprintf(stderr, "raw firmware too big\n"); return 1; }
    const uint8_t *check = ug + h->header_length;
    if (memcmp(check + 256 + 5, "SIG=TUYA,", 9) == 0) { fprintf(stderr, "check desc says signed, simulator local partition unsigned\n"); return 1; }

    uint32_t ota_sum = bsum(ug + h->header_length + 512, h->ota_file_len - h->header_length - 512);
    uint32_t stored_ota_sum; memcpy(&stored_ota_sum, check, 4);
    if (ota_sum != stored_ota_sum) { fprintf(stderr, "ota file sum mismatch %x %x\n", ota_sum, stored_ota_sum); return 1; }
    uint32_t stored_raw_sum; memcpy(&stored_raw_sum, check + 256, 4);

    /* __bl_do_xz_ota: feed 128-byte input buffers, 4 KiB output buffer */
    xz_crc32_init();
    struct xz_dec *s = xz_dec_init(XZ_DYNALLOC, 4 * 1024);
    if (!s) { fprintf(stderr, "xz_dec_init failed\n"); return 1; }
    struct xz_buf b;
    uint8_t *in = malloc(128), *out = malloc(4096);
    b.in = in; b.in_size = 0; b.in_pos = 0; b.out = out; b.out_size = 4096; b.out_pos = 0;
    uint32_t data_ofs = h->header_length + 512;
    uint32_t data_len = h->ota_file_len - data_ofs;
    uint32_t readed = 0, write_len = 0, out_sum = 0;
    enum xz_ret ret;
    int done = 0;
    for (;;) {
        if (b.in_pos == b.in_size) {
            uint32_t n = (readed + 128 < data_len) ? 128 : data_len - readed;
            if (n == 0) { fprintf(stderr, "xz input exhausted before stream end\n"); return 1; }
            memcpy(in, ug + data_ofs + readed, n);
            b.in_pos = 0; b.in_size = n; readed += n;
        }
        ret = xz_dec_run(s, &b);
        if (b.out_pos == 4096) {
            uint32_t chunk_sum = bsum(out, b.out_pos);
            out_sum += chunk_sum;
            write_len += b.out_pos;
            b.out_pos = 0;
        }
        if (ret == XZ_OK) continue;
        if (ret == XZ_STREAM_END) {
            out_sum += bsum(out, b.out_pos);
            write_len += b.out_pos;
            b.out_pos = 0;
            done = 1;
            break;
        }
        fprintf(stderr, "xz error %d\n", (int)ret);
        return 1;
    }
    xz_dec_end(s);
    if (!done) return 1;
    if (write_len != h->raw_data_len) { fprintf(stderr, "raw len mismatch: xz gave %u, header says %u\n", write_len, h->raw_data_len); return 1; }
    if (out_sum != stored_raw_sum) { fprintf(stderr, "raw sum mismatch: xz gave %x, check desc says %x\n", out_sum, stored_raw_sum); return 1; }
    if (write_len != (uint32_t)rlen) { fprintf(stderr, "raw len differs from reference file\n"); return 1; }

    printf("UG_ACCEPTED vendor_code_checks: size=%ld header_len=%u dest=%s version=%s raw_len=%u ota_sum=%x raw_sum=%x\n",
           flen, h->header_length, dest, h->raw_data_version, write_len, ota_sum, out_sum);
    free(ug); free(raw); free(in); free(out);
    return 0;
}
