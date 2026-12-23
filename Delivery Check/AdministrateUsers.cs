using System;
using System.Collections.Generic;
using System.Windows.Forms;

namespace Delivery_Check
{
    public partial class AdministrateUsers : Form
    {
        private List<UserDto> _users = new List<UserDto>();

        public AdministrateUsers()
        {
            InitializeComponent();
        }

        private void AdministrateUsers_Load(object sender, EventArgs e)
        {
            UpdateUserSelected();
        }

        private void UpdateUserSelected()
        {
            userSelected.Items.Clear();
            userSelected.Items.Add("Добавить пользователя");
            _users = new List<UserDto>();

            try
            {
                _users = ApiClient.Instance.GetUsers();
                foreach (UserDto u in _users)
                {
                    string label = u.Deleted ? $"{u.Login} (удалён)" : u.Login;
                    userSelected.Items.Add(label);
                }
            }
            catch (ApiException ex)
            {
                Notification notification = new Notification();
                notification.SetAlert(AlertType.Error, "Не удалось загрузить пользователей: " + ex.Message, "Ошибка");
            }
            userSelected.SelectedIndex = 0;
        }

        private UserDto GetSelectedUser()
        {
            int idx = userSelected.SelectedIndex - 1;
            if (idx < 0 || idx >= _users.Count) return null;
            return _users[idx];
        }

        private void UserSelected_SelectedIndexChanged(object sender, EventArgs e)
        {
            bool isCreateUser = (userSelected.SelectedIndex == 0);

            showLogin.Visible = isCreateUser;
            showPassword.Visible = isCreateUser;
            setLogin.Visible = isCreateUser;
            setPassword.Visible = isCreateUser;

            showChangeUserPassword.Visible = !isCreateUser;
            setNewPasswordFromUser.Visible = !isCreateUser;

            logInfo.Items.Clear();
            if (isCreateUser)
            {
                logInfo.Items.Add("Nothing.");
                return;
            }

            UserDto selected = GetSelectedUser();
            if (selected == null) return;

            try
            {
                List<AuditEntryDto> logs = ApiClient.Instance.GetAudit(selected.Login);
                if (logs.Count == 0)
                {
                    logInfo.Items.Add("Нет записей.");
                }
                else
                {
                    foreach (AuditEntryDto entry in logs)
                    {
                        logInfo.Items.Add($"{entry.CreatedAt} | {entry.CaptionAction} | {entry.Action}");
                    }
                }
            }
            catch (ApiException ex)
            {
                logInfo.Items.Add("Ошибка загрузки аудита: " + ex.Message);
            }
        }

        private void SaveSettings_Click(object sender, EventArgs e)
        {
            try
            {
                if (userSelected.SelectedIndex == 0)
                {
                    string newLogin = (setLogin.Text ?? "").Trim();
                    string newPass = setPassword.Text ?? "";
                    if (string.IsNullOrEmpty(newLogin) || newPass.Length < 4)
                    {
                        Notification err = new Notification();
                        err.SetAlert(AlertType.Error, "Укажите логин и пароль (от 4 символов)", "Ошибка");
                        return;
                    }
                    ApiClient.Instance.CreateUser(newLogin, newPass, isAdmin: false);
                    Notification notification = new Notification();
                    notification.SetAlert(AlertType.Success, $"Пользователь {newLogin} успешно создан", "Успешно");
                    setLogin.Text = "";
                    setPassword.Text = "";
                }
                else
                {
                    UserDto selected = GetSelectedUser();
                    if (selected == null) return;
                    string newPass = setNewPasswordFromUser.Text ?? "";
                    if (newPass.Length < 4)
                    {
                        Notification err = new Notification();
                        err.SetAlert(AlertType.Error, "Пароль должен быть не короче 4 символов", "Ошибка");
                        return;
                    }
                    ApiClient.Instance.UpdateUserPassword(selected.Id, newPass);
                    Notification notification = new Notification();
                    notification.SetAlert(AlertType.Success, $"Пароль для пользователя {selected.Login} успешно обновлен!", "Успешно");
                    setNewPasswordFromUser.Text = "";
                }
                UpdateUserSelected();
            }
            catch (ApiException ex)
            {
                Notification notification = new Notification();
                notification.SetAlert(AlertType.Error, ex.Message, "Ошибка");
            }
        }

        private void DeleteUser_Click(object sender, EventArgs e)
        {
            UserDto selected = GetSelectedUser();
            if (selected == null)
            {
                Notification notification = new Notification();
                notification.SetAlert(AlertType.Error, "Выберите пользователя которого хотите удалить", "Ошибка");
                return;
            }

            try
            {
                ApiClient.Instance.DeleteUser(selected.Id);
                Notification notification = new Notification();
                notification.SetAlert(AlertType.Success, $"Пользователь {selected.Login} успешно удален", "Успешно");
                UpdateUserSelected();
            }
            catch (ApiException ex)
            {
                Notification notification = new Notification();
                notification.SetAlert(AlertType.Error, ex.Message, "Ошибка");
            }
        }
    }
}
