// InputProbe: an iOS 6 app that logs the input UIKit hands it, so checks can compare what the
// host sent with what an app sees. Each line starts with "probe:".
// Touches: "began|moved|ended|cancelled N of M", N touches in the call and M in the event.

typedef signed char BOOL;
#define YES ((BOOL)1)
#define nil ((id)0)
typedef float CGFloat;
typedef unsigned int NSUInteger;
typedef struct { CGFloat x, y; } CGPoint;
typedef struct { CGFloat width, height; } CGSize;
typedef struct { CGPoint origin; CGSize size; } CGRect;
typedef struct objc_class *Class;
typedef struct objc_object { Class isa; } *id;

__attribute__((objc_root_class))
@interface NSObject {
    Class isa;
}
+ (id)alloc;
- (id)init;
- (id)autorelease;
@end

@class NSDictionary;
@interface NSString : NSObject
@end
@interface NSSet : NSObject
- (NSUInteger)count;
@end
@interface UIEvent : NSObject
- (NSSet *)allTouches;
@end
@interface UIColor : NSObject
+ (UIColor *)colorWithWhite:(CGFloat)white alpha:(CGFloat)alpha;
@end
@interface UIResponder : NSObject
@end
@interface UIView : UIResponder
- (id)initWithFrame:(CGRect)frame;
- (void)setMultipleTouchEnabled:(BOOL)enabled;
- (void)setBackgroundColor:(UIColor *)color;
@end
@interface UIWindow : UIView
- (void)makeKeyAndVisible;
- (void)setRootViewController:(id)controller;
@end
@interface UIViewController : UIResponder
- (void)setView:(UIView *)view;
@end
@interface UIScreen : NSObject
+ (UIScreen *)mainScreen;
- (CGRect)bounds;
@end
@interface UIApplication : UIResponder
- (void)setStatusBarHidden:(BOOL)hidden;
@end

extern void NSLog(NSString *format, ...);
extern int UIApplicationMain(int argc, char *argv[], NSString *principal, NSString *delegate);

@interface ProbeView : UIView
@end

@implementation ProbeView
- (void)log:(const char *)phase touches:(NSSet *)touches event:(UIEvent *)event {
    NSLog(@"probe: %s %u of %u", phase, [touches count], [[event allTouches] count]);
}
- (void)touchesBegan:(NSSet *)touches withEvent:(UIEvent *)event {
    [self log:"began" touches:touches event:event];
}
- (void)touchesMoved:(NSSet *)touches withEvent:(UIEvent *)event {
    [self log:"moved" touches:touches event:event];
}
- (void)touchesEnded:(NSSet *)touches withEvent:(UIEvent *)event {
    [self log:"ended" touches:touches event:event];
}
- (void)touchesCancelled:(NSSet *)touches withEvent:(UIEvent *)event {
    [self log:"cancelled" touches:touches event:event];
}
@end

@interface ProbeDelegate : UIResponder {
    UIWindow *window;
}
@end

@implementation ProbeDelegate
- (BOOL)application:(UIApplication *)application didFinishLaunchingWithOptions:(NSDictionary *)options {
    [application setStatusBarHidden:YES];
    CGRect bounds = [[UIScreen mainScreen] bounds];
    window = [[UIWindow alloc] initWithFrame:bounds];
    ProbeView *view = [[[ProbeView alloc] initWithFrame:bounds] autorelease];
    [view setMultipleTouchEnabled:YES];
    [view setBackgroundColor:[UIColor colorWithWhite:0.2f alpha:1]];
    UIViewController *controller = [[UIViewController alloc] init];
    [controller setView:view];
    [window setRootViewController:controller];
    [window makeKeyAndVisible];
    NSLog(@"probe: ready");
    return YES;
}
@end

int main(int argc, char *argv[]) {
    return UIApplicationMain(argc, argv, nil, @"ProbeDelegate");
}
