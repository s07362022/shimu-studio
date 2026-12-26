using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Windows.Forms;
using System.Reflection;
[assembly: AssemblyTitle("拾幕 Studio")]
[assembly: AssemblyDescription("Windows desktop launcher for Shimu Studio")]
[assembly: AssemblyVersion("1.0.0.0")]
internal static class Launcher {
    [STAThread]
    static int Main(string[] args) {
        var dir = AppDomain.CurrentDomain.BaseDirectory;
        bool check = args.Length==1 && args[0]=="--self-test";
        try {
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            string[] choices = {
                Path.Combine(dir, ".venv", "Scripts", "pythonw.exe"),
                Path.Combine(local, "Programs", "Python", "Python310", "pythonw.exe")
            };
            var python = choices.FirstOrDefault(File.Exists) ?? "pythonw.exe";
            var run = new ProcessStartInfo(python) {
                WorkingDirectory=dir,UseShellExecute=false,CreateNoWindow=true,
                Arguments="-X utf8 -B shimu.py " + (check ? "--self-test" :
                    String.Join(" ", args.Where(File.Exists).Select(a => "\"" + Path.GetFullPath(a) + "\"")))
            };
            run.EnvironmentVariables["PYTHONUTF8"]="1";
            run.EnvironmentVariables["PYTHONIOENCODING"]="utf-8";
            using (var child = Process.Start(run)) {
                if (!check) return 0;
                child.WaitForExit();
                return child.ExitCode;
            }
        } catch (Exception ex) {
            if(!check) MessageBox.Show("請確認已安裝 Python 與 PySide6。\n"+ex.Message, "拾幕 Studio");
            return 1;
        }
    }
}
