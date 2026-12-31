// macOS login agent. Build with the absolute path of this source file.
#import <Cocoa/Cocoa.h>
#import <Security/Security.h>
#include <unistd.h>

static NSString *const service = @"local.codex-router.serve";
static NSDictionary *item(void) {
    return @{(id)kSecClass: (id)kSecClassGenericPassword,
             (id)kSecAttrService: service, (id)kSecAttrAccount: @"OpenCode Go"};
}

static int setup(void) {
    NSApplication *app = [NSApplication sharedApplication];
    [app setActivationPolicy:NSApplicationActivationPolicyAccessory];
    NSMenu *bar = [NSMenu new];
    [bar addItem:[NSMenuItem new]];
    NSMenuItem *edit = [NSMenuItem new];
    [bar addItem:edit];
    edit.submenu = [[NSMenu alloc] initWithTitle:@"Правка"];
    [edit.submenu addItemWithTitle:@"Вставить" action:@selector(paste:) keyEquivalent:@"v"];
    [edit.submenu addItemWithTitle:@"Выбрать всё" action:@selector(selectAll:) keyEquivalent:@"a"];
    app.mainMenu = bar;
    NSAlert *alert = [NSAlert new];
    alert.messageText = @"Codex Router — фоновый запуск";
    alert.informativeText = @"Введите ключ OpenCode Go. Router сохранит его в связке ключей macOS и будет использовать при входе в систему. Новое значение заменит прежний ключ Router.";
    NSSecureTextField *field = [[NSSecureTextField alloc] initWithFrame:NSMakeRect(0,0,390,26)];
    field.placeholderString = @"API-ключ OpenCode Go";
    alert.accessoryView = field;
    [alert addButtonWithTitle:@"Сохранить"];
    [alert addButtonWithTitle:@"Отмена"];
    alert.window.initialFirstResponder = field;
    [app activateIgnoringOtherApps:YES];
    if ([alert runModal] != NSAlertFirstButtonReturn) return 2;
    NSString *key = [field.stringValue stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet];
    NSData *value = [key dataUsingEncoding:NSASCIIStringEncoding];
    if (value.length < 10 || value.length > 1024 ||
        [key rangeOfCharacterFromSet:NSCharacterSet.whitespaceAndNewlineCharacterSet].location != NSNotFound) return 3;
    NSMutableDictionary *attrs = [item() mutableCopy];
    attrs[(id)kSecValueData] = value;
    OSStatus status = SecItemAdd((CFDictionaryRef)attrs, NULL);
    if (status == errSecDuplicateItem)
        status = SecItemUpdate((CFDictionaryRef)item(), (CFDictionaryRef)@{(id)kSecValueData:value});
    if (status) fprintf(stderr, "Keychain: %d\n", (int)status);
    return status ? 1 : 0;
}

int main(int argc, char **argv) {
    @autoreleasepool {
        if (argc != 2) return 64;
        if (!strcmp(argv[1],"setup")) return setup();
        if (strcmp(argv[1],"serve")) return 64;
        NSMutableDictionary *query = [item() mutableCopy];
        query[(id)kSecReturnData] = @YES;
        CFTypeRef result = NULL;
        OSStatus status = SecItemCopyMatching((CFDictionaryRef)query, &result);
        if (status) { fprintf(stderr, "Keychain: %d\n", (int)status); return 1; }
        NSData *data = (NSData *)result;
        // The key travels only through an anonymous pipe to the fixed Router script.
        int fd[2];
        if (!data.length || data.length > 1024 || pipe(fd) ||
            write(fd[1],data.bytes,data.length) != (ssize_t)data.length) return 1;
        close(fd[1]);
        if (dup2(fd[0],STDIN_FILENO) < 0) return 1;
        if (fd[0] != STDIN_FILENO) close(fd[0]);
        NSString *script = [[@__FILE__ stringByDeletingLastPathComponent] stringByAppendingPathComponent:@"router.py"];
        if (!script.isAbsolutePath) return 1;
        execl("/usr/bin/python3","python3","-E","-s","-B",script.fileSystemRepresentation,"serve","keychain",NULL);
        return 1;
    }
}
