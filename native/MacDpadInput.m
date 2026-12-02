#import <Foundation/Foundation.h>
#import <GameController/GameController.h>
#include <stdint.h>

typedef struct {
    uintptr_t identity;
    int32_t family;
    float lx, ly, rx, ry, lt, rt, dx, dy;
    uint32_t buttons;
} Ror2MacGamepad;

static int gamepad_family(GCController *controller, GCExtendedGamepad *pad) {
    if (@available(macOS 11.3, *)) {
        if ([pad isKindOfClass:GCDualSenseGamepad.class]) return 1;
    }
    NSString *name = controller.vendorName;
    if (name.length == 0) return 0;
    if ([name caseInsensitiveCompare:@"DualSense Wireless Controller"] == NSOrderedSame ||
        [name caseInsensitiveCompare:@"Sony DualSense"] == NSOrderedSame) return 1;
    if ([name caseInsensitiveCompare:@"8BitDo Ultimate 2 Wireless"] == NSOrderedSame ||
        [name caseInsensitiveCompare:@"8BitDo Ultimate 2 Wireless Controller"] == NSOrderedSame ||
        [name caseInsensitiveCompare:@"8BitDo Ultimate 2"] == NSOrderedSame ||
        [name caseInsensitiveCompare:@"8BitDo Ultimate 2 Controller for PC"] == NSOrderedSame ||
        [name caseInsensitiveCompare:@"8BitDo Ultimate 2 Wireless Controller for PC"] == NSOrderedSame) return 2;
    return 0;
}

static void read_gamepad(GCExtendedGamepad *pad, Ror2MacGamepad *state) {
    state->lx = pad.leftThumbstick.xAxis.value;
    state->ly = pad.leftThumbstick.yAxis.value;
    state->rx = pad.rightThumbstick.xAxis.value;
    state->ry = pad.rightThumbstick.yAxis.value;
    state->lt = pad.leftTrigger.value;
    state->rt = pad.rightTrigger.value;
    state->dx = pad.dpad.xAxis.value;
    state->dy = pad.dpad.yAxis.value;
    // Keep the accepted generic joystick layout used by the port's Rewired maps.
    GCControllerButtonInput *buttons[] = {
        pad.buttonA, pad.buttonB, nil, pad.buttonX, pad.buttonY, nil,
        pad.leftShoulder, pad.rightShoulder, nil, nil, pad.buttonOptions,
        pad.buttonMenu, nil, pad.leftThumbstickButton, pad.rightThumbstickButton,
    };
    state->buttons = 0;
    for (unsigned i = 0; i < sizeof(buttons) / sizeof(*buttons); ++i) {
        if (buttons[i].pressed) state->buttons |= UINT32_C(1) << i;
    }
}

__attribute__((visibility("default"))) int ror2_mac_gamepads(Ror2MacGamepad *states, int capacity) {
    if (!states || capacity <= 0) return 0;
    @autoreleasepool {
        int count = 0;
        for (GCController *controller in GCController.controllers) {
            GCExtendedGamepad *pad = controller.extendedGamepad;
            if (!pad) continue;
            int family = gamepad_family(controller, pad);
            if (!family) continue;
            Ror2MacGamepad state = {.identity = (uintptr_t)(__bridge void *)controller, .family = family};
            read_gamepad(pad, &state);
            states[count++] = state;
            if (count == capacity) break;
        }
        return count;
    }
}

// Unity's main run loop services GameController connection/state notifications.
// No background input, callbacks, synthetic events or persistent controller pointer.
__attribute__((visibility("default"))) int ror2_mac_dpad(float *x, float *y) {
    if (!x || !y) return 0;
    *x = *y = 0;
    @autoreleasepool {
        int count = 0;
        float dx = 0, dy = 0;
        for (GCController *controller in GCController.controllers) {
            NSString *name = controller.vendorName;
            BOOL matches = [name caseInsensitiveCompare:@"Xbox Wireless Controller"] == NSOrderedSame ||
                [name caseInsensitiveCompare:@"Microsoft Xbox Wireless Controller"] == NSOrderedSame;
            if (!name || !matches || !controller.extendedGamepad) continue;
            count++;
            dx = controller.extendedGamepad.dpad.xAxis.value;
            dy = controller.extendedGamepad.dpad.yAxis.value;
        }
        if (count == 1) { *x = dx; *y = dy; }
        return count;
    }
}
