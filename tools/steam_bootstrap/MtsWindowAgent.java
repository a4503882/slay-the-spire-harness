package sts.harness;

import java.io.InputStream;
import java.lang.instrument.ClassFileTransformer;
import java.lang.instrument.Instrumentation;
import java.security.ProtectionDomain;
import java.util.Arrays;
import javassist.ClassPool;
import javassist.CtClass;
import javassist.CtMethod;
import javassist.LoaderClassPath;
import javassist.expr.ExprEditor;
import javassist.expr.MethodCall;
import javassist.CannotCompileException;

/** Suppress only the pinned MTS launcher's initial log-window display. */
public final class MtsWindowAgent {
    private static final String TARGET = "com.evacipated.cardcrawl.modthespire.Loader";
    private static final String STARTUP = "lambda$main$1";
    private static boolean transformed;

    private static byte[] patchLoader() throws Exception {
        ClassLoader loader = MtsWindowAgent.class.getClassLoader();
        ClassPool pool = new ClassPool(true);
        pool.insertClassPath(new LoaderClassPath(loader));
        CtClass type;
        try (InputStream input = loader.getResourceAsStream(TARGET.replace('.', '/') + ".class")) {
            if (input == null) throw new IllegalStateException("Pinned ModTheSpire Loader is unavailable");
            type = pool.makeClass(input);
        }
        final int[] changes = {0};
        CtMethod startup = type.getDeclaredMethod(STARTUP);
        startup.instrument(new ExprEditor() {
            @Override public void edit(MethodCall call) throws CannotCompileException {
                if ("com.evacipated.cardcrawl.modthespire.ui.ModSelectWindow".equals(call.getClassName())
                        && "setVisible".equals(call.getMethodName())
                        && "(Z)V".equals(call.getSignature())) {
                    call.replace("{ $proceed(false); }");
                    changes[0]++;
                }
            }
        });
        if (changes[0] != 1) throw new IllegalStateException("Unexpected MTS startup visibility contract");
        byte[] result = type.toBytecode();

        // Every other Loader method, including crash recovery, stays byte-identical.
        ClassPool originalPool = new ClassPool(true);
        originalPool.insertClassPath(new LoaderClassPath(loader));
        CtClass original;
        try (InputStream input = loader.getResourceAsStream(TARGET.replace('.', '/') + ".class")) {
            original = originalPool.makeClass(input);
        }
        for (CtMethod method : original.getDeclaredMethods()) {
            if (!STARTUP.equals(method.getName()) && method.getMethodInfo2().getCodeAttribute() != null) {
                CtMethod after = type.getMethod(method.getName(), method.getSignature());
                if (!Arrays.equals(method.getMethodInfo2().getCodeAttribute().getCode(),
                                   after.getMethodInfo2().getCodeAttribute().getCode())) {
                    throw new IllegalStateException("MTS method changed outside startup: " + method.getName());
                }
            }
        }
        original.detach();
        type.detach();
        return result;
    }

    public static void premain(String args, Instrumentation instrumentation) throws Exception {
        final byte[] patched = patchLoader();
        instrumentation.addTransformer(new ClassFileTransformer() {
            @Override public byte[] transform(ClassLoader loader, String name, Class<?> redefining,
                                              ProtectionDomain domain, byte[] bytes) {
                if (TARGET.replace('.', '/').equals(name)) {
                    transformed = true;
                    return patched;
                }
                return null;
            }
        });
    }

    public static void main(String[] args) throws Exception {
        if (args.length != 1 || !"--self-test".equals(args[0])) {
            throw new IllegalArgumentException("Only --self-test is supported");
        }
        // Load/verify the transformed class without initializing MTS or opening UI.
        Class.forName(TARGET, false, MtsWindowAgent.class.getClassLoader());
        if (!transformed) throw new IllegalStateException("MTS window agent was not applied");
        System.out.println("STS_MTS_WINDOW_AGENT_OK");
    }
}
