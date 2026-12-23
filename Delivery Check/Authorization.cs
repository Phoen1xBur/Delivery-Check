using System;
using System.Drawing;
using System.Net;
using System.Windows.Forms;

namespace Delivery_Check
{
    public partial class Authorization : Form
    {
        public bool userAuth { get; private set; } = false;
        public bool isAdmin { get; private set; } = false;

        public Authorization()
        {
            InitializeComponent();
        }

        private void Authorization_Load(object sender, EventArgs e)
        {
            login.Text = ApiClient.Instance.SavedLogin;

            if (ApiClient.Instance.HasSavedToken)
            {
                try
                {
                    UserDto me = ApiClient.Instance.GetMe();
                    userAuth = true;
                    isAdmin = me.IsAdmin;
                    this.Close();
                    return;
                }
                catch (UnauthorizedApiException)
                {
                    // Saved token expired or revoked; prompt user to sign in again.
                }
                catch (ApiException ex)
                {
                    wrongPass.ForeColor = Color.Red;
                    wrongPass.Text = ex.Message;
                    wrongPass.Visible = true;
                }
            }
        }

        private void btnAuth_Click(object sender, EventArgs e)
        {
            wrongPass.Visible = false;
            string enteredLogin = (login.Text ?? "").Trim();
            string enteredPassword = password.Text ?? "";

            if (string.IsNullOrEmpty(enteredLogin) || string.IsNullOrEmpty(enteredPassword))
            {
                wrongPass.ForeColor = Color.Red;
                wrongPass.Text = "Введите логин и пароль";
                wrongPass.Visible = true;
                return;
            }

            try
            {
                UserDto user = ApiClient.Instance.Login(enteredLogin, enteredPassword);
                wrongPass.ForeColor = Color.Green;
                wrongPass.Text = "Вход";
                wrongPass.Visible = true;
                userAuth = true;
                isAdmin = user.IsAdmin;
                this.Close();
            }
            catch (UnauthorizedApiException)
            {
                wrongPass.ForeColor = Color.Red;
                wrongPass.Text = "Неверный логин или пароль";
                wrongPass.Visible = true;
            }
            catch (ApiException ex)
            {
                wrongPass.ForeColor = Color.Red;
                wrongPass.Text = (int)ex.StatusCode == 429
                    ? "Слишком много попыток. Подождите."
                    : ex.Message;
                wrongPass.Visible = true;
            }
        }
    }
}
