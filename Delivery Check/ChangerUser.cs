using System;
using System.Windows.Forms;

namespace Delivery_Check
{
    public partial class ChangerPasswordUser : Form
    {
        public ChangerPasswordUser()
        {
            InitializeComponent();
        }

        private void ChangerUser_Load(object sender, EventArgs e)
        {
            login.Text = ApiClient.Instance.CurrentLogin;
        }

        private void changePassword_Click(object sender, EventArgs e)
        {
            wrongPass.Visible = false;
            string oldPw = lastPassword.Text ?? "";
            string newPw = newPassword.Text ?? "";

            if (newPw.Length < 4)
            {
                wrongPass.Text = "Новый пароль должен быть не короче 4 символов";
                wrongPass.Visible = true;
                return;
            }

            try
            {
                ApiClient.Instance.ChangeOwnPassword(oldPw, newPw);
                MessageBox.Show("Пароль успешно изменён. Войдите заново.", "Успешно", MessageBoxButtons.OK, MessageBoxIcon.Information);
                Application.Exit();
            }
            catch (ApiException ex)
            {
                wrongPass.Text = ex.Message;
                wrongPass.Visible = true;
            }
        }
    }
}
