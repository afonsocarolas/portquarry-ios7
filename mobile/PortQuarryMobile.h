#ifndef PORTQUARRY_MOBILE_H
#define PORTQUARRY_MOBILE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef void (*pq_frame_handler)(void *context, const uint32_t *pixels,
                                 uint32_t width, uint32_t height);
typedef void (*pq_import_progress)(void *context, double fraction);

/// Unpacks and verifies a firmware archive into a new generation on the calling thread.
bool pq_install_firmware(const char *archive, const char *destination, pq_import_progress progress,
                         void *context, char *error, size_t capacity);

/// Use these functions on a single dedicated worker thread. The callbacks borrow their data only
/// for the duration of the call. On failure, the functions write a NUL-terminated UTF-8 error.
bool pq_guest_open(const char *root, const char *executable, char *error, size_t capacity);
bool pq_guest_open_ipa(const char *root, const char *archive, const char *scratch,
                       bool autoplay, char *error, size_t capacity);
/// Returns 1 for a frame, 0 for a timeout, and -1 for an error.
int32_t pq_guest_render(uint32_t timeout_ms, pq_frame_handler frame, void *context,
                        char *error, size_t capacity);
bool pq_guest_touch(uint32_t phase, float x, float y);
void pq_guest_close(void);

#endif
