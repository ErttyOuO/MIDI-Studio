using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using System.Security.Cryptography;

class Studio : ApplicationContext {
    static readonly string root = AppDomain.CurrentDomain.BaseDirectory;
    static readonly string log = Path.Combine(root,"desktop.log");
    static string Hash(string file) {
        using(var h=SHA256.Create())
        using(var stream=File.OpenRead(file))
            return BitConverter.ToString(h.ComputeHash(stream)).Replace("-","");
    }
    static bool Ready() {
        string stamp = @".downloads\setup.sha256";
        return File.Exists(stamp) && File.ReadAllText(stamp).Trim().EndsWith(":"+Hash("setup.ps1")+":"+Hash("requirements.txt"))
            && File.Exists(@".venv\Scripts\python.exe") && Directory.Exists(@"engine\amt\src")
            && File.Exists(@"assets\GeneralUser-GS.sf2") && File.Exists(@".downloads\basic-pitch\basic_pitch\saved_models\icassp_2022\nmp.onnx")
            && File.Exists(@"engine\amt\logs\2024\mc13_256_g4_all_v7_mt3f_sqr_rms_moe_wf4_n8k2_silu_rope_rp_b80_ps2\checkpoints\model.ckpt");
    }
    static void Prepare() {
        if(Ready()) return;
        var info=new ProcessStartInfo(Path.Combine(Environment.SystemDirectory,@"WindowsPowerShell\v1.0\powershell.exe"),
            "-NoProfile -ExecutionPolicy Bypass -File \""+Path.Combine(root,"setup.ps1")+"\"") { UseShellExecute=false,WorkingDirectory=root };
        using(var p=Process.Start(info)) {
            p.WaitForExit();
            if(p.ExitCode!=0 || !Ready()) throw new Exception("安裝依賴未完成。請確認網路與磁碟空間，再開啟 MIDI Studio 重試。");
        }
        Environment.SetEnvironmentVariable("PATH",Environment.GetEnvironmentVariable("PATH",EnvironmentVariableTarget.Machine)+";"+Environment.GetEnvironmentVariable("PATH",EnvironmentVariableTarget.User));
    }
    static EventWaitHandle wake;
    static bool diagnostic;
    [STAThread] static int Main(string[] args) {
        Directory.SetCurrentDirectory(root);
        Application.EnableVisualStyles();
        bool first;
        using(var running=new Mutex(false,@"Local\MIDIStudio.Desktop.Running"))
        using(wake=new EventWaitHandle(false,EventResetMode.AutoReset,@"Local\MIDIStudio.Desktop.Open",out first)) {
            if(!first){wake.Set(); return 0;}
            try {
                Prepare();
                if(Array.IndexOf(args,"--prepare")>=0) return 0;
                diagnostic=Array.IndexOf(args,"--diagnose")>=0;
                Application.Run(new Studio());
                return 0;
            } catch(Exception ex) { MessageBox.Show(ex.Message,"MIDI Studio"); return 1; }
        }
    }
    NotifyIcon tray = new NotifyIcon();
    Process service = new Process();
    Control dispatcher = new Control();
    string url;
    void Open(){
        if(url==null) return;
        foreach(string dir in new[]{Environment.GetFolderPath(Environment.SpecialFolder.ProgramFilesX86),Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles),Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData)})
        foreach(string browser in new[]{@"Microsoft\Edge\Application\msedge.exe",@"Google\Chrome\Application\chrome.exe"}){
            string exe=Path.Combine(dir,browser);
            if(File.Exists(exe)){ Process.Start(exe,"--app="+url); return; }
        }
        Process.Start(url);
    }
    void Receive(string line){
        if(line=="BUSY"){MessageBox.Show("仍有工作進行中，請等完成後再結束。","MIDI Studio");return;}
        int i=line.IndexOf("http://127.0.0.1:",StringComparison.Ordinal);
        Uri address;
        if(url==null && i>=0 && Uri.TryCreate(line.Substring(i).Trim(),UriKind.Absolute,out address) && address.Host=="127.0.0.1" && address.AbsolutePath=="/"){
            url=address.GetLeftPart(UriPartial.Authority)+"/";
            tray.Text="MIDI Studio · 雙擊開啟";
            if(diagnostic) {
                using(var client=new System.Net.WebClient()) {
                    client.Proxy=null;
                    var page=client.DownloadString(url);
                    var jobs=client.DownloadString(url+"jobs");
                    File.AppendAllText(log,"Ready: "+page.Contains("localOpen")+" / "+jobs.StartsWith("[")+Environment.NewLine);
                }
                service.StandardInput.WriteLine("exit");
            } else Open();
        }
    }
    public Studio(){
        dispatcher.CreateControl();
        tray.Icon=Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        tray.Text="MIDI Studio · 正在載入歌曲庫";
        tray.ContextMenuStrip=new ContextMenuStrip();
        tray.ContextMenuStrip.Items.Add("開啟 MIDI Studio",null,delegate{Open();});
        tray.ContextMenuStrip.Items.Add("結束本機服務",null,delegate{
            if(url!=null && !service.HasExited && MessageBox.Show("請先儲存編修並關閉工作區。確定要結束服務？","MIDI Studio",MessageBoxButtons.YesNo)==DialogResult.Yes)
                service.StandardInput.WriteLine("exit");
        });
        tray.DoubleClick+=delegate{ Open(); };
        tray.Visible=true;
        File.WriteAllText(log,"");
        var info=new ProcessStartInfo(Path.Combine(root,@".venv\Scripts\python.exe"),"-u app.py --desktop --no-browser"){
            UseShellExecute=false,CreateNoWindow=true,WorkingDirectory=root,RedirectStandardInput=true,
            RedirectStandardOutput=true,RedirectStandardError=true,StandardOutputEncoding=Encoding.UTF8,StandardErrorEncoding=Encoding.UTF8
        };
        info.EnvironmentVariables["PYTHONUTF8"]="1";
        service.StartInfo=info;
        service.OutputDataReceived+=(o,e)=>{if(e.Data!=null) dispatcher.BeginInvoke(new Action<string>(Receive),e.Data);};
        service.ErrorDataReceived+=(o,e)=>{if(e.Data!=null) try{File.AppendAllText(log,e.Data+Environment.NewLine);}catch(IOException){}};
        service.Start();
        service.BeginErrorReadLine();
        service.BeginOutputReadLine();
        ThreadPool.QueueUserWorkItem(delegate {
            service.WaitForExit();
            dispatcher.BeginInvoke(new Action(delegate{
                tray.Dispose();
                if(service.ExitCode!=0) MessageBox.Show("服務未能正常啟動或已中斷。請查看 "+log,"MIDI Studio");
                ExitThread();
            }));
        });
        ThreadPool.RegisterWaitForSingleObject(wake,delegate{dispatcher.BeginInvoke(new Action(Open));},null,-1,false);
    }
}
