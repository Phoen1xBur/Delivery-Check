using System;
using System.Windows.Forms;

namespace Delivery_Check
{
    public partial class OrderForm : Form
    {
        public OrderForm()
        {
            InitializeComponent();
            date.MinDate = DateTime.Now.AddDays(1);
        }

        private void SendButton_Click(object sender, EventArgs e)
        {
            string desc = (description.Text ?? "").Trim();
            if (desc.Length == 0)
            {
                Notification notification = new Notification();
                notification.SetAlert(AlertType.Error, "Введите корректное описание!", "Ошибка");
                return;
            }

            try
            {
                ApiClient.Instance.CreateOrder(date.Value.Date, desc);
                this.Close();
                Notification notification = new Notification();
                notification.SetAlert(AlertType.Success, $"Создание предзаказа на дату {date.Value:dd.MM.yyyy}", "Предзаказ");
            }
            catch (ApiException ex)
            {
                Notification notification = new Notification();
                notification.SetAlert(AlertType.Error, "Ошибка создания предзаказа: " + ex.Message, "Ошибка");
            }
        }
    }
}
