package sts.harness;

import java.io.File;
import java.lang.ProcessBuilder;

/** Entry selected by the existing game launcher configuration; no game code here. */
public final class SteamBootstrap {
    public static void main(String[] args) throws Exception {
        if (args.length == 1 && "--self-test".equals(args[0])) {
            System.out.println("STS_STEAM_BOOTSTRAP_OK");
            return;
        }
        String project = System.getProperty("sts.harness.project");
        String python = System.getProperty("sts.harness.pythonw");
        if (project == null || python == null || !new File(python).isFile()
                || !new File(project, "src/sts_harness/steam_launch.py").isFile()) {
            throw new IllegalStateException("Spire Command installation is incomplete; run its installer again.");
        }
        File logs = new File(project, "artifacts/steam-live");
        if (!logs.isDirectory() && !logs.mkdirs()) {
            throw new IllegalStateException("Cannot create Spire Command launch log directory.");
        }
        ProcessBuilder builder = new ProcessBuilder(python, "-m", "sts_harness.steam_launch", "--project-root", project);
        builder.directory(new File(project));
        builder.environment().put("PYTHONPATH", new File(project, "src").getAbsolutePath());
        builder.redirectErrorStream(true);
        builder.redirectOutput(ProcessBuilder.Redirect.appendTo(new File(logs, "bootstrap.log")));
        int result = builder.start().waitFor();
        if (result != 0) {
            throw new IllegalStateException("Spire Command launch failed. See artifacts/steam-live/last-launch.json.");
        }
    }
}
