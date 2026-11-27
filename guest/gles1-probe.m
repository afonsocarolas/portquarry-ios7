// Probe the original iOS 6 EAGL and OpenGL ES entry points, with no app assets.
typedef unsigned GLenum;
typedef unsigned GLuint;
typedef int GLsizei;
typedef unsigned char GLubyte;

@interface EAGLContext
+ (id)alloc;
- (id)initWithAPI:(unsigned)api;
+ (unsigned char)setCurrentContext:(EAGLContext *)context;
@end

extern const GLubyte *glGetString(GLenum);
extern void glGenFramebuffersOES(GLsizei, GLuint *);
extern void glBindFramebufferOES(GLenum, GLuint);
extern void glGenRenderbuffersOES(GLsizei, GLuint *);
extern void glBindRenderbufferOES(GLenum, GLuint);
extern void glRenderbufferStorageOES(GLenum, GLenum, GLsizei, GLsizei);
extern void glFramebufferRenderbufferOES(GLenum, GLenum, GLenum, GLuint);
extern GLenum glCheckFramebufferStatusOES(GLenum);
extern void glViewport(int, int, GLsizei, GLsizei);
extern void glClearColor(float, float, float, float);
extern void glClear(GLenum);
extern void glEnableClientState(GLenum);
extern void glVertexPointer(int, GLenum, GLsizei, const void *);
extern void glColorPointer(int, GLenum, GLsizei, const void *);
extern void glDrawArrays(GLenum, int, GLsizei);
extern void glReadPixels(int, int, GLsizei, GLsizei, GLenum, GLenum, void *);
extern void guest_exit(int) __attribute__((noreturn));
extern void guest_write(int, const void *, unsigned);

enum {
    GL_FRAMEBUFFER_OES = 0x8d40,
    GL_RENDERBUFFER_OES = 0x8d41,
    GL_COLOR_ATTACHMENT0_OES = 0x8ce0,
    GL_FRAMEBUFFER_COMPLETE_OES = 0x8cd5,
    GL_COLOR_BUFFER_BIT = 0x4000,
    GL_RGBA4_OES = 0x8056,
    GL_RGBA = 0x1908,
    GL_VERSION = 0x1f02,
    GL_UNSIGNED_BYTE = 0x1401,
    GL_FLOAT = 0x1406,
    GL_VERTEX_ARRAY = 0x8074,
    GL_COLOR_ARRAY = 0x8076,
    GL_TRIANGLES = 4
};

static void expect_pixel(GLubyte red, GLubyte green, GLubyte blue, int error) {
    GLubyte pixel[4] = {0};
    glReadPixels(8, 8, 1, 1, GL_RGBA, GL_UNSIGNED_BYTE, pixel);
    if (pixel[0] != red || pixel[1] != green || pixel[2] != blue || pixel[3] != 255)
        guest_exit(error);
}

void start(void) {
    EAGLContext *context = [[EAGLContext alloc] initWithAPI:1];
    if (!context || ![EAGLContext setCurrentContext:context] || !glGetString(GL_VERSION))
        guest_exit(1);

    GLuint framebuffer = 0, renderbuffer = 0;
    glGenFramebuffersOES(1, &framebuffer);
    glBindFramebufferOES(GL_FRAMEBUFFER_OES, framebuffer);
    glGenRenderbuffersOES(1, &renderbuffer);
    glBindRenderbufferOES(GL_RENDERBUFFER_OES, renderbuffer);
    glRenderbufferStorageOES(GL_RENDERBUFFER_OES, GL_RGBA4_OES, 16, 16);
    glFramebufferRenderbufferOES(GL_FRAMEBUFFER_OES, GL_COLOR_ATTACHMENT0_OES,
                                 GL_RENDERBUFFER_OES, renderbuffer);
    if (glCheckFramebufferStatusOES(GL_FRAMEBUFFER_OES) != GL_FRAMEBUFFER_COMPLETE_OES)
        guest_exit(2);

    glViewport(0, 0, 16, 16);
    glClearColor(1.0f, 0.0f, 0.0f, 1.0f);
    glClear(GL_COLOR_BUFFER_BIT);
    expect_pixel(255, 0, 0, 3);

    const float vertices[] = {-1.0f, -1.0f, 1.0f, -1.0f, 0.0f, 1.0f};
    const GLubyte green[] = {0, 255, 0, 255, 0, 255, 0, 255, 0, 255, 0, 255};
    glEnableClientState(GL_VERTEX_ARRAY);
    glEnableClientState(GL_COLOR_ARRAY);
    glVertexPointer(2, GL_FLOAT, 0, vertices);
    glColorPointer(4, GL_UNSIGNED_BYTE, 0, green);
    glDrawArrays(GL_TRIANGLES, 0, 3);
    expect_pixel(0, 255, 0, 4);

    static const char message[] = "PASS: iOS 6 EAGL GLES 1 framebuffer, client arrays, and pixel readback\n";
    guest_write(1, message, sizeof message - 1);
    guest_exit(0);
}
