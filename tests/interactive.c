/* Known input/output fixture for both the LLDB API and Windows host checks. */
#include <stdio.h>
#include <string.h>
#include <unistd.h>

int main(void) {
    char line[256];
    fprintf(stderr, "started pid=%ld\n", (long)getpid());
    for (int i = 1; i <= 3; ++i) {
        printf("Input %d: ", i);
        fflush(stdout);
        if (!fgets(line, sizeof(line), stdin))
            return 2;
        line[strcspn(line, "\r\n")] = 0;
        printf("Accepted %d: [%s]\n", i, line);
    }
    puts("Complete");
    return 0;
}
