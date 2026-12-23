using System;
using System.Net;
using System.Windows.Forms;

namespace Delivery_Check
{
    static class Program
    {
        /// <summary>
        /// Главная точка входа для приложения.
        /// </summary>
        [STAThread]
        static void Main()
        {
            ServicePointManager.SecurityProtocol |= SecurityProtocolType.Tls12;
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);

            Authorization loginForm = new Authorization();
            Application.Run(loginForm);

            if (loginForm.userAuth)
            {
                Application.Run(new MainForm(loginForm.isAdmin));
            }
        }
    }
}
