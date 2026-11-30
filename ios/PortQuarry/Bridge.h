#ifndef PORTQUARRY_BRIDGE_H
#define PORTQUARRY_BRIDGE_H

#include "../../mobile/PortQuarryMobile.h"

/// Runs a Python module to completion on the calling thread.
int pq_python_run(const char *home, const char *app_path, const char *module);

/// Raises KeyboardInterrupt in the thread that is running Python.
void pq_python_interrupt(void);

#endif
