// Own the macOS bundle identity while embedding the existing Python environment.
#import <Foundation/Foundation.h>
#include <dlfcn.h>
#include <stdlib.h>
#include <string.h>

typedef int (*KakiPythonMain)(int, char **);

int main(int argc, const char *argv[]) {
    KakiPythonMain run = NULL;
    char **arguments = calloc((size_t)argc + 3, sizeof(char *));
    if (!arguments) return 1;
    @autoreleasepool {
        NSBundle *bundle = [NSBundle mainBundle];
        NSString *file = [[bundle resourcePath] stringByAppendingPathComponent:@"launcher.json"];
        NSData *data = [NSData dataWithContentsOfFile:file];
        NSError *error = nil;
        NSDictionary *settings = data ? [NSJSONSerialization JSONObjectWithData:data options:0 error:&error] : nil;
        NSString *python = settings[@"python"];
        NSString *library = settings[@"library"];
        if (![python isKindOfClass:[NSString class]] || ![library isKindOfClass:[NSString class]]) {
            fprintf(stderr, "Kaki: launcher configuration is unavailable; reinstall the App.\n");
            return 1;
        }
        void *handle = dlopen(library.fileSystemRepresentation, RTLD_NOW | RTLD_GLOBAL);
        if (!handle) {
            fprintf(stderr, "Kaki: Python runtime is unavailable; reinstall the App.\n");
            return 1;
        }
        run = (KakiPythonMain)dlsym(handle, "Py_BytesMain");
        if (!run) {
            fprintf(stderr, "Kaki: Python 3.12 entry point is unavailable.\n");
            return 1;
        }
        NSString *home = NSHomeDirectory();
        NSString *path = [NSString stringWithFormat:@"%@/.local/bin:%@/go/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:%s", home, home, getenv("PATH") ?: ""];
        setenv("PATH", path.UTF8String, 1);
        arguments[0] = strdup(python.fileSystemRepresentation);
    }
    if (!arguments[0]) { free(arguments); return 1; }
    arguments[1] = "-m";
    arguments[2] = "kaki.desktop";
    for (int i = 1; i < argc; i++) arguments[i + 2] = (char *)argv[i];
    // Drain the bootstrap pool BEFORE Python starts. Draining PyObjC objects after
    // Py_BytesMain finalizes Python would call into an interpreter that no longer exists.
    int status = run(argc + 2, arguments);
    free(arguments[0]);
    free(arguments);
    return status;
}
