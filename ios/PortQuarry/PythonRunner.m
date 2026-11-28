#import <Foundation/Foundation.h>
#import <Python/Python.h>
#import "Bridge.h"

static int fail(PyConfig *config, PyStatus status, const char *step) {
    NSLog(@"PortQuarry: Python failed to %s: %s", step, status.err_msg ? status.err_msg : "unknown error");
    PyConfig_Clear(config);
    return 120;
}

/// Quotes a C string as a Python string literal.
static NSString *pq_python_literal(const char *text) {
    NSString *escaped = [[NSString stringWithUTF8String:text] stringByReplacingOccurrencesOfString:@"\\" withString:@"\\\\"];
    escaped = [escaped stringByReplacingOccurrencesOfString:@"'" withString:@"\\'"];
    return [NSString stringWithFormat:@"'%@'", escaped];
}

int pq_python_run(const char *home, const char *app_path, const char *module) {
    PyPreConfig preconfig;
    PyConfig config;
    PyStatus status;
    wchar_t *text;

    PyPreConfig_InitIsolatedConfig(&preconfig);
    PyConfig_InitIsolatedConfig(&config);
    preconfig.utf8_mode = 1;
    config.use_system_logger = 1;
    config.buffered_stdio = 0;
    config.write_bytecode = 0;
    // KeyboardInterrupt is how the app stops a running guest.
    config.install_signal_handlers = 1;

    status = Py_PreInitialize(&preconfig);
    if (PyStatus_Exception(status)) return fail(&config, status, "pre-initialize");

    text = Py_DecodeLocale(home, NULL);
    status = PyConfig_SetString(&config, &config.home, text);
    PyMem_RawFree(text);
    if (PyStatus_Exception(status)) return fail(&config, status, "set its home");

    status = Py_InitializeFromConfig(&config);
    if (PyStatus_Exception(status)) return fail(&config, status, "initialize");
    PyConfig_Clear(&config);

    // The app's own modules sit beside the standard library in the bundle.
    NSString *program = [NSString stringWithFormat:
        @"import sys, runpy\nsys.path.insert(0, %@)\nruntime_module = %@\n"
         "try:\n    runpy.run_module(runtime_module, run_name='__main__', alter_sys=True)\n"
         "except SystemExit as stop:\n    code = stop.code if isinstance(stop.code, int) else 0\n"
         "else:\n    code = 0\n",
        pq_python_literal(app_path), pq_python_literal(module)];
    int code = 121;
    if (PyRun_SimpleString(program.UTF8String) == 0) {
        PyObject *value = PyDict_GetItemString(PyModule_GetDict(PyImport_AddModule("__main__")), "code");
        if (value != NULL && PyLong_Check(value)) code = (int)PyLong_AsLong(value);
    }
    Py_FinalizeEx();
    return code;
}

void pq_python_interrupt(void) {
    PyErr_SetInterrupt();
}
