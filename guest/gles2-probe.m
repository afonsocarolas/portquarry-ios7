// Exercise guest GLES 2 shaders, client indices and a texture-backed framebuffer.
typedef unsigned GLenum;
typedef unsigned GLuint;

@interface EAGLContext
+ (id)alloc;
- (id)initWithAPI:(unsigned)api;
+ (unsigned char)setCurrentContext:(EAGLContext *)context;
@end

extern void glGenFramebuffers(int, GLuint *);
extern void glBindFramebuffer(GLenum, GLuint);
extern void glGenTextures(int, GLuint *);
extern void glBindTexture(GLenum, GLuint);
extern void glTexParameteri(GLenum, GLenum, int);
extern void glTexImage2D(GLenum, int, int, int, int, int, GLenum, GLenum, const void *);
extern void glFramebufferTexture2D(GLenum, GLenum, GLenum, GLuint, int);
extern GLenum glCheckFramebufferStatus(GLenum);
extern GLuint glCreateShader(GLenum);
extern void glShaderSource(GLuint, int, const char *const *, const int *);
extern void glCompileShader(GLuint);
extern void glGetShaderiv(GLuint, GLenum, int *);
extern GLuint glCreateProgram(void);
extern void glAttachShader(GLuint, GLuint);
extern void glLinkProgram(GLuint);
extern void glGetProgramiv(GLuint, GLenum, int *);
extern void glUseProgram(GLuint);
extern int glGetAttribLocation(GLuint, const char *);
extern int glGetUniformLocation(GLuint, const char *);
extern void glUniformMatrix4fv(int, int, unsigned char, const float *);
extern void glEnableVertexAttribArray(GLuint);
extern void glVertexAttribPointer(GLuint, int, GLenum, unsigned char, int, const void *);
extern void glDrawElements(GLenum, int, GLenum, const void *);
extern void glDrawArrays(GLenum, int, int);
extern void glViewport(int, int, int, int);
extern void glClearColor(float, float, float, float);
extern void glClear(GLenum);
extern void glReadPixels(int, int, int, int, GLenum, GLenum, void *);
extern void guest_exit(int) __attribute__((noreturn));
extern void guest_write(int, const void *, unsigned);

enum {
    GL_FRAMEBUFFER = 0x8d40, GL_FRAMEBUFFER_COMPLETE = 0x8cd5, GL_COLOR_ATTACHMENT0 = 0x8ce0,
    GL_TEXTURE_2D = 0x0de1, GL_TEXTURE_MIN_FILTER = 0x2801, GL_NEAREST = 0x2600,
    GL_RGBA = 0x1908, GL_COLOR_BUFFER_BIT = 0x4000,
    GL_TRIANGLES = 4, GL_UNSIGNED_BYTE = 0x1401, GL_UNSIGNED_SHORT = 0x1403, GL_FLOAT = 0x1406,
    GL_VERTEX_SHADER = 0x8b31, GL_FRAGMENT_SHADER = 0x8b30, GL_COMPILE_STATUS = 0x8b81, GL_LINK_STATUS = 0x8b82
};

static void expect_green(int error) {
    unsigned char pixel[4] = {0};
    glReadPixels(8, 8, 1, 1, GL_RGBA, GL_UNSIGNED_BYTE, pixel);
    if (pixel[0] || pixel[1] != 255 || pixel[2] || pixel[3] != 255)
        guest_exit(error);
}

void start(void) {
    EAGLContext *context = [[EAGLContext alloc] initWithAPI:2];
    if (!context || ![EAGLContext setCurrentContext:context])
        guest_exit(1);

    GLuint texture = 0, framebuffer = 0;
    glGenTextures(1, &texture);
    glBindTexture(GL_TEXTURE_2D, texture);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, 16, 16, 0, GL_RGBA, GL_UNSIGNED_BYTE, 0);
    glGenFramebuffers(1, &framebuffer);
    glBindFramebuffer(GL_FRAMEBUFFER, framebuffer);
    glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, texture, 0);
    if (glCheckFramebufferStatus(GL_FRAMEBUFFER) != GL_FRAMEBUFFER_COMPLETE)
        guest_exit(2);

    static const char vertex_declarations[] = "#version 100\nattribute highp vec2 position; uniform mat4 transform;";
    static const char *const vertex[] = {vertex_declarations, "void main(){ gl_Position = transform * vec4(position,0.0,1.0); }"};
    static const int vertex_lengths[] = {sizeof vertex_declarations - 1, -1};
    static const char *const fragment[] = {"precision lowp float;", "void main(){ gl_FragColor = vec4(0.0,1.0,0.0,1.0); }"};
    GLuint vs = glCreateShader(GL_VERTEX_SHADER), fs = glCreateShader(GL_FRAGMENT_SHADER);
    glShaderSource(vs, 2, vertex, vertex_lengths);
    glShaderSource(fs, 2, fragment, 0);
    glCompileShader(vs);
    glCompileShader(fs);
    int ok = 0;
    glGetShaderiv(vs, GL_COMPILE_STATUS, &ok);
    if (!ok)
        guest_exit(3);
    glGetShaderiv(fs, GL_COMPILE_STATUS, &ok);
    if (!ok)
        guest_exit(4);
    GLuint program = glCreateProgram();
    glAttachShader(program, vs);
    glAttachShader(program, fs);
    glLinkProgram(program);
    glGetProgramiv(program, GL_LINK_STATUS, &ok);
    if (!ok)
        guest_exit(5);
    glUseProgram(program);
    int position = glGetAttribLocation(program, "position");
    int transform = glGetUniformLocation(program, "transform");
    if (position < 0 || transform < 0 || glGetAttribLocation(program, "absent") != -1)
        guest_exit(6);

    static const float matrix[] = {1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1};
    static const float vertices[] = {3, 3, -1, -1, 3, -1, -1, 3};
    static const unsigned short indices[] = {1, 2, 3};
    glViewport(0, 0, 16, 16);
    glClearColor(1, 0, 0, 1);
    glClear(GL_COLOR_BUFFER_BIT);
    glUniformMatrix4fv(transform, 1, 0, matrix);
    glEnableVertexAttribArray(position);
    glVertexAttribPointer(position, 2, GL_FLOAT, 0, 2 * sizeof(float), vertices);
    glDrawElements(GL_TRIANGLES, 3, GL_UNSIGNED_SHORT, indices);
    expect_green(7);
    glClear(GL_COLOR_BUFFER_BIT);
    glDrawArrays(GL_TRIANGLES, 1, 3);
    expect_green(8);

    static const char message[] = "PASS: iOS 6 EAGL GLES 2 shaders, texture framebuffer, and indexed client arrays\n";
    guest_write(1, message, sizeof message - 1);
    guest_exit(0);
}
