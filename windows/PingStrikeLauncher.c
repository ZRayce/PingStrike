#define WIN32_LEAN_AND_MEAN
#include <windows.h>

#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define INPUT_LIMIT 128
#define PATH_LIMIT 4096

static int file_exists(const char *path) {
    DWORD attrs = GetFileAttributesA(path);
    return attrs != INVALID_FILE_ATTRIBUTES && !(attrs & FILE_ATTRIBUTE_DIRECTORY);
}

static int join_client_path(char *out, size_t out_size, const char *dir) {
    int written = snprintf(out, out_size, "%s\\client.py", dir);
    return written > 0 && (size_t)written < out_size;
}

static void trim_newline(char *text) {
    size_t len = strlen(text);
    while (len > 0 && (text[len - 1] == '\n' || text[len - 1] == '\r')) {
        text[len - 1] = '\0';
        len--;
    }
}

static int valid_name(const char *text) {
    size_t i;
    size_t len = strlen(text);
    if (len == 0 || len > 16) {
        return 0;
    }
    for (i = 0; i < len; i++) {
        unsigned char ch = (unsigned char)text[i];
        if (!isalnum(ch) && ch != '_' && ch != '-') {
            return 0;
        }
    }
    return 1;
}

static int valid_host(const char *text) {
    size_t i;
    size_t len = strlen(text);
    if (len == 0 || len > 96) {
        return 0;
    }
    for (i = 0; i < len; i++) {
        unsigned char ch = (unsigned char)text[i];
        if (!isalnum(ch) && ch != '.' && ch != '-' && ch != ':' && ch != '_') {
            return 0;
        }
    }
    return 1;
}

static int valid_port(const char *text) {
    long port;
    char *end = NULL;
    if (text[0] == '\0') {
        return 0;
    }
    port = strtol(text, &end, 10);
    return end != NULL && *end == '\0' && port >= 1 && port <= 65535;
}

static void read_value(const char *label, const char *fallback, char *out, size_t out_size) {
    printf("%s [%s]: ", label, fallback);
    fflush(stdout);
    if (fgets(out, (int)out_size, stdin) == NULL) {
        strncpy(out, fallback, out_size - 1);
        out[out_size - 1] = '\0';
        return;
    }
    trim_newline(out);
    if (out[0] == '\0') {
        strncpy(out, fallback, out_size - 1);
        out[out_size - 1] = '\0';
    }
}

static int find_project_dir(char *out, size_t out_size) {
    char exe_path[PATH_LIMIT];
    char *last_slash;
    DWORD len = GetModuleFileNameA(NULL, exe_path, sizeof(exe_path));
    if (len == 0 || len >= sizeof(exe_path)) {
        return 0;
    }

    last_slash = strrchr(exe_path, '\\');
    if (last_slash == NULL) {
        return 0;
    }
    *last_slash = '\0';

    snprintf(out, out_size, "%s", exe_path);
    if (join_client_path(exe_path, sizeof(exe_path), out) && file_exists(exe_path)) {
        return 1;
    }

    last_slash = strrchr(out, '\\');
    if (last_slash == NULL) {
        return 0;
    }
    *last_slash = '\0';
    return join_client_path(exe_path, sizeof(exe_path), out) && file_exists(exe_path);
}

static int launch_command(const char *project_dir, const char *command) {
    char cmd[PATH_LIMIT * 2];
    STARTUPINFOA startup;
    PROCESS_INFORMATION process;
    DWORD exit_code;

    snprintf(cmd, sizeof(cmd), "cmd.exe /k %s", command);
    ZeroMemory(&startup, sizeof(startup));
    ZeroMemory(&process, sizeof(process));
    startup.cb = sizeof(startup);

    if (!CreateProcessA(NULL, cmd, NULL, NULL, FALSE, CREATE_NEW_CONSOLE, NULL, project_dir, &startup, &process)) {
        exit_code = GetLastError();
        fprintf(stderr, "failed to launch command, Windows error %lu\n", exit_code);
        return 0;
    }

    CloseHandle(process.hThread);
    CloseHandle(process.hProcess);
    return 1;
}

int main(void) {
    char project_dir[PATH_LIMIT];
    char choice[INPUT_LIMIT];
    char host[INPUT_LIMIT];
    char port[INPUT_LIMIT];
    char name[INPUT_LIMIT];
    char command[PATH_LIMIT];

    if (!find_project_dir(project_dir, sizeof(project_dir))) {
        fprintf(stderr, "client.py was not found next to PingStrike.exe or in its parent folder.\n");
        fprintf(stderr, "Keep the downloaded repository files together, then run again.\n");
        return 1;
    }

    printf("PingStrike Launcher\n");
    printf("===================\n");
    printf("1. Host server\n");
    printf("2. Join server\n");
    printf("3. Local bot demo\n");
    printf("4. Exit\n");
    printf("> ");
    fflush(stdout);

    if (fgets(choice, sizeof(choice), stdin) == NULL) {
        return 1;
    }
    trim_newline(choice);

    if (strcmp(choice, "1") == 0) {
        read_value("Port", "5050", port, sizeof(port));
        if (!valid_port(port)) {
            fprintf(stderr, "invalid port\n");
            return 2;
        }
        snprintf(command, sizeof(command), "py -3 server.py --host 0.0.0.0 --port %s || python server.py --host 0.0.0.0 --port %s", port, port);
        return launch_command(project_dir, command) ? 0 : 1;
    }

    if (strcmp(choice, "2") == 0) {
        read_value("Host", "127.0.0.1", host, sizeof(host));
        read_value("Port", "5050", port, sizeof(port));
        read_value("Name", "Player", name, sizeof(name));
        if (!valid_host(host) || !valid_port(port) || !valid_name(name)) {
            fprintf(stderr, "invalid host, port, or name\n");
            return 2;
        }
        snprintf(command, sizeof(command), "py -3 client.py --host %s --port %s --name %s || python client.py --host %s --port %s --name %s", host, port, name, host, port, name);
        return launch_command(project_dir, command) ? 0 : 1;
    }

    if (strcmp(choice, "3") == 0) {
        launch_command(project_dir, "py -3 server.py --host 127.0.0.1 --port 5050 || python server.py --host 127.0.0.1 --port 5050");
        Sleep(1000);
        launch_command(project_dir, "py -3 client.py --host 127.0.0.1 --port 5050 --name Alpha --bot --bot-min-ms 150 --bot-max-ms 550 || python client.py --host 127.0.0.1 --port 5050 --name Alpha --bot --bot-min-ms 150 --bot-max-ms 550");
        launch_command(project_dir, "py -3 client.py --host 127.0.0.1 --port 5050 --name Bravo --bot --bot-min-ms 220 --bot-max-ms 700 || python client.py --host 127.0.0.1 --port 5050 --name Bravo --bot --bot-min-ms 220 --bot-max-ms 700");
        return 0;
    }

    return 0;
}
