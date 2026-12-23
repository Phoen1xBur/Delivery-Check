using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Globalization;
using System.Windows.Forms;

namespace Delivery_Check
{
   public partial class MainForm : Form
   {
      private DateTime counterForCheckUpdateDB = DateTime.Now;
      private DateTime timeInterval = DateTime.Now;
      private List<Order> allOrders = new List<Order>();
      private byte filter = GridFilterName.all;
      private List<string> OrgIds = new List<string>();

      private readonly ColorTable colorTable = new ColorTable();
      private readonly bool isAdmin;

      public MainForm(bool isAdmin)
      {
         this.isAdmin = isAdmin;
         InitializeComponent();
      }

      private void MainForm_Load(object sender, EventArgs e)
      {
         try
         {
            List<OrganizationDto> orgs = ApiClient.Instance.GetOrganizations();
            OrgIds = new List<string>();
            foreach (OrganizationDto org in orgs)
            {
               OrgIds.Add(org.OrgId);
               filterOrgId.Items.Add(org.OrgName);
            }
         }
         catch (UnauthorizedApiException)
         {
            HandleUnauthorized();
            return;
         }
         catch (ApiException ex)
         {
            ShowError("Не удалось загрузить организации: " + ex.Message);
         }

         filterBox.SelectedIndex = GridFilterName.delivery;
         filterOrgId.SelectedIndex = 0;

         btnSucceeded.BackColor = colorTable.Succeeded;
         btnLatecomer.BackColor = colorTable.Latecomer;

         if (isAdmin)
         {
            ToolStripMenuItem item = new ToolStripMenuItem("Администрирование");
            ToolStripMenuItem subMenu = new ToolStripMenuItem("Редактирование пользователей");
            item.DropDownItems.Add(subMenu);
            subMenu.Click += new EventHandler(EditUsers);
            func.DropDownItems.Add(item);
         }
      }

      private void HandleUnauthorized()
      {
         timer.Enabled = false;
         MessageBox.Show("Сессия истекла или была отозвана. Войдите снова.", "Авторизация", MessageBoxButtons.OK, MessageBoxIcon.Warning);
         Application.Exit();
      }

      private static void ShowError(string message)
      {
         Notification notification = new Notification();
         notification.SetAlert(AlertType.Error, message, "Ошибка");
      }

      private void EditUsers(object sender, EventArgs e)
      {
         new AdministrateUsers().Show();
      }

      private void UpdateGrid()
      {
         grid.EditMode = DataGridViewEditMode.EditProgrammatically;
         try
         {
            allOrders = GetAllOrders();
            UpdateValueAllTable();
            SortedGrid();
         }
         finally
         {
            grid.EditMode = DataGridViewEditMode.EditOnKeystrokeOrF2;
         }
      }

      private void UpdateValueAllTable()
      {
         DateTime timeMagnitka = TimeZoneInfo.ConvertTimeBySystemTimeZoneId(
            DateTime.UtcNow, "Russian Standard Time").AddHours(2);

         foreach (Order order in allOrders)
         {
            if (order == null) continue;
            if (filter == GridFilterName.all || order.isDelivery == filter)
            {
               if (!CheckOrderInTable(order.GetCode(), order.Description))
               {
                  if (filterOrgId.SelectedIndex > 0 && filterOrgId.SelectedIndex - 1 < OrgIds.Count)
                  {
                     if (OrgIds[filterOrgId.SelectedIndex - 1] != order.OrgId)
                     {
                        continue;
                     }
                  }
                  grid.Rows.Add();
                  int rowsCount = grid.Rows.Count - 1;
                  order.PutInTable(grid.Rows[rowsCount]);
                  UpdateColor(grid.Rows[rowsCount]);
               }
            }

            if ((filter == GridFilterName.all || order.isDelivery == filter) &&
               order.CourierReceived == "" && order.CourierGave == DateTime.MinValue &&
               order.CanDelivered.ToString("HH:mm") != "00:00" &&
               TimeSpan.Zero <= order.CanDelivered.Subtract(timeMagnitka) &&
               order.CanDelivered.Subtract(timeMagnitka) <= TimeSpan.FromMinutes(20))
            {
               Notification notification = new Notification();
               notification.SetAlert(AlertType.Warning, "Заказ скоро сгорит! Уточните у курьера о его доставке. Осталось менее 20 мин.", $"Заказ № {order.GetCode()}");
            }
         }
      }

      private bool CheckOrderInTable(int codeOrder, string description)
      {
         for (int i = 0; i < grid.Rows.Count; i++)
         {
            if (codeOrder == 0)
            {
               string rowDesc = grid[GridColumnName.description, i].Value?.ToString() ?? "";
               if (rowDesc == (description ?? "")) return true;
            }
            else
            {
               object codeVal = grid[GridColumnName.code, i].Value;
               if (codeVal != null && Convert.ToInt32(codeVal) == codeOrder) return true;
            }
         }
         return false;
      }

      private List<Order> GetAllOrders()
      {
         List<Order> orders = new List<Order>();
         try
         {
            List<OrderDto> dtos = ApiClient.Instance.GetOrders(setDateDialog.Value.Date);
            if (dtos.Count == 0)
            {
               Notification notification = new Notification();
               notification.SetAlert(AlertType.Warning, "На этот день, заказов нет!", "Внимание");
               orders.Add(new Order());
               return orders;
            }

            foreach (OrderDto dto in dtos)
            {
               if (dto.Deleted) continue;
               orders.Add(Order.FromDto(dto));
            }
         }
         catch (UnauthorizedApiException)
         {
            HandleUnauthorized();
         }
         catch (ApiException ex)
         {
            ShowError("Ошибка загрузки заказов: " + ex.Message);
         }
         return orders;
      }

      #region Another Functions
      private void SortedGrid()
      {
         if (grid.SortedColumn != null) grid.Sort(grid.SortedColumn, GetSortDirection(grid.SortOrder));
         else grid.Sort(grid.Columns[GridColumnName.code], GetSortDirection(grid.SortOrder));
      }

      private ListSortDirection GetSortDirection(System.Windows.Forms.SortOrder sortOrder)
      {
         if (sortOrder == System.Windows.Forms.SortOrder.Ascending) return ListSortDirection.Ascending;
         else return ListSortDirection.Descending;
      }

      private void Timer_Tick(object sender, EventArgs e)
      {
         timeInterval = timeInterval.AddSeconds(1);
         TimeSpan time_interval = (counterForCheckUpdateDB - timeInterval) + TimeSpan.FromMinutes(1.5);
         toolStripLabel1.Text = time_interval.ToString(@"m\:ss");
         if (time_interval <= TimeSpan.Zero)
         {
            counterForCheckUpdateDB = DateTime.Now;
            timeInterval = DateTime.Now;
            UpdateGrid();
         }
      }

      private void Grid_CellEndEdit(object sender, DataGridViewCellEventArgs e)
      {
         try
         {
            DataGridViewCell cell = grid[e.ColumnIndex, e.RowIndex];
            string cellStr = cell.Value?.ToString() ?? "";
            int code = Convert.ToInt32(grid[GridColumnName.code, e.RowIndex].Value ?? 0);
            Order order = GetOrderByCode(code);

            if (order.Id == 0)
            {
               return;
            }

            if (e.ColumnIndex == GridColumnName.courerReceived)
            {
               order.ApiUpdateCourierReceived(cellStr);
            }
            else if (e.ColumnIndex == GridColumnName.courerGave)
            {
               if (cellStr == "")
               {
                  grid[GridColumnName.last, e.RowIndex].Value = "";
                  order.ApiUpdateCourierGave(DateTime.MinValue, "");
               }
               else if (cellStr.Length != 5 || !DateTime.TryParseExact(cellStr, "HH:mm", CultureInfo.InvariantCulture, DateTimeStyles.None, out DateTime courierGaveTime))
               {
                  MessageBox.Show("Введите корректное время (ЧЧ:ММ)!", "Ошибка", MessageBoxButtons.OK, MessageBoxIcon.Error);
                  cell.Value = "";
                  return;
               }
               else
               {
                  string lastVal = ComputeLastAndUpdateCell(e.RowIndex) ?? "";
                  order.ApiUpdateCourierGave(courierGaveTime, lastVal);
               }
            }
            else if (e.ColumnIndex == GridColumnName.canDelivered)
            {
               if (cellStr.Length != 5 || !DateTime.TryParseExact(cellStr, "HH:mm", CultureInfo.InvariantCulture, DateTimeStyles.None, out DateTime canDeliveredTime))
               {
                  MessageBox.Show("Введите корректное время (ЧЧ:ММ)!", "Ошибка", MessageBoxButtons.OK, MessageBoxIcon.Error);
                  cell.Value = order.CanDelivered.ToString("HH:mm");
                  return;
               }
               string lastVal = ComputeLastAndUpdateCell(e.RowIndex);
               order.ApiUpdateCanDelivery(canDeliveredTime, lastVal);
            }
            else if (e.ColumnIndex == GridColumnName.description)
            {
               order.ApiUpdateDescription(cellStr);
            }

            UpdateColor(grid.Rows[e.RowIndex]);
         }
         catch (UnauthorizedApiException)
         {
            HandleUnauthorized();
         }
         catch (ApiException ex)
         {
            ShowError("Не удалось сохранить изменения: " + ex.Message);
         }
         catch (InvalidOperationException ex)
         {
            ShowError(ex.Message);
         }
         finally
         {
            timer.Enabled = true;
            toolBtnCheckUpdatedGrid.Enabled = true;
            toolBtnCheckUpdatedNewOrder.Enabled = true;
         }
      }

      private void Grid_CellBeginEdit(object sender, DataGridViewCellCancelEventArgs e)
      {
         timer.Enabled = false;
         toolBtnCheckUpdatedGrid.Enabled = false;
         toolBtnCheckUpdatedNewOrder.Enabled = false;
      }

      private Order GetOrderByCode(int code)
      {
         foreach (Order order in allOrders)
         {
            if (order.IsItCode(code))
            {
               return order;
            }
         }
         throw new InvalidOperationException($"Указан неверный номер заказа. №: {code}");
      }

      private string ComputeLastAndUpdateCell(int rowIndex)
      {
         string courierGaveStr = grid[GridColumnName.courerGave, rowIndex].Value?.ToString() ?? "";
         string canDeliveredStr = grid[GridColumnName.canDelivered, rowIndex].Value?.ToString() ?? "";
         if (!DateTime.TryParseExact(courierGaveStr, "HH:mm", CultureInfo.InvariantCulture, DateTimeStyles.None, out DateTime courierGaveTime) ||
             !DateTime.TryParseExact(canDeliveredStr, "HH:mm", CultureInfo.InvariantCulture, DateTimeStyles.None, out DateTime canDeliveredTime))
         {
            return null;
         }
         TimeSpan time = canDeliveredTime - courierGaveTime;
         char ch = (time >= TimeSpan.Zero) ? '+' : '-';
         string formatted = ch + time.ToString(@"h\:mm");
         grid[GridColumnName.last, rowIndex].Value = formatted;
         return formatted;
      }

      private void SetRowWhite(DataGridViewRow row)
      {
         SetRowColor(row, System.Drawing.Color.White);
      }

      private void SetRowColor(DataGridViewRow row, System.Drawing.Color color)
      {
         row.DefaultCellStyle.BackColor = color;
      }

      private void UpdateColor(DataGridViewRow row)
      {
         string last = row.Cells[GridColumnName.last].Value?.ToString() ?? "";
         if (last == "")
         {
            SetRowWhite(row);
         }
         else if (last[0] == '+')
         {
            SetRowColor(row, colorTable.Succeeded);
         }
         else
         {
            SetRowColor(row, colorTable.Latecomer);
         }
      }

      private void UpdateAllColor()
      {
         for (int i = 0; i < grid.Rows.Count; i++)
         {
            UpdateColor(grid.Rows[i]);
         }
      }

      private void BtnSucceeded_Click(object sender, EventArgs e)
      {
         colorTable.SetSucceeded(UpdateButtonColor(colorTable.Succeeded));
         btnSucceeded.BackColor = colorTable.Succeeded;
         UpdateAllColor();
      }

      private void BtnLatecomer_Click(object sender, EventArgs e)
      {
         colorTable.SetLatecomer(UpdateButtonColor(colorTable.Latecomer));
         btnLatecomer.BackColor = colorTable.Latecomer;
         UpdateAllColor();
      }

      private System.Drawing.Color UpdateButtonColor(System.Drawing.Color btnColor)
      {
         ColorDialog colorDialog = new ColorDialog
         {
            FullOpen = true,
            Color = btnColor
         };
         DialogResult result = colorDialog.ShowDialog();
         return result == DialogResult.Cancel ? btnColor : colorDialog.Color;
      }
      #endregion

      private void SetDateDialog_ValueChanged(object sender, EventArgs e)
      {
         grid.Rows.Clear();
         UpdateGrid();
      }

      private void Grid_UserDeletingRow(object sender, DataGridViewRowCancelEventArgs e)
      {
         DataGridViewCellCollection cell = e.Row.Cells;
         string cellAddrPhone = cell[GridColumnName.addrPhone].Value?.ToString() ?? "";
         if (cellAddrPhone.Length > 45) cellAddrPhone = cellAddrPhone.Substring(0, 45) + "...";
         DialogResult result = MessageBox.Show(
             $"Вы уверенны, что хотите удалить заказ с номером: {cell[GridColumnName.code].Value}?" +
             $";\n{cellAddrPhone}",
             "Уведомление", MessageBoxButtons.YesNo, MessageBoxIcon.Information);
         if (result == DialogResult.No) { e.Cancel = true; return; }

         int code = Convert.ToInt32(cell[GridColumnName.code].Value ?? 0);
         Order order = GetOrderByCode(code);
         if (order.Id == 0) { e.Cancel = true; return; }

         try
         {
            order.ApiDelete();
            Notification notification = new Notification();
            notification.SetAlert(AlertType.Info, $"Заказ №{order.GetCode()} успешно удален.", "Уведомление");
         }
         catch (UnauthorizedApiException)
         {
            e.Cancel = true;
            HandleUnauthorized();
         }
         catch (ApiException ex)
         {
            e.Cancel = true;
            ShowError($"Не получилось удалить заказ №{order.GetCode()}: {ex.Message}");
         }
      }

      private void ToolBtnCheckUpdatedGrid_Click(object sender, EventArgs e)
      {
         grid.Rows.Clear();
         UpdateGrid();
      }

      private void ToolBtnCheckUpdatedNewOrder_Click(object sender, EventArgs e)
      {
         counterForCheckUpdateDB = DateTime.Now;
         timeInterval = DateTime.Now;
         UpdateGrid();
      }

      private void ToolStripComboBox1_SelectedIndexChanged(object sender, EventArgs e)
      {
         string searchType = sender.ToString().Split(',')[0];
         filter = searchType switch
         {
            "Все" => GridFilterName.all,
            "Самовывозы" => GridFilterName.noDelivery,
            _ => GridFilterName.delivery,
         };
         grid.Rows.Clear();
         UpdateGrid();
      }

      private void filterOrg_SelectedIndexChanged(object sender, EventArgs e)
      {
         grid.Rows.Clear();
         UpdateGrid();
      }

      private void CreateOrder_Click(object sender, EventArgs e)
      {
         _ = new OrderForm().ShowDialog();
      }

      private void ChangerPasswordUser_Click(object sender, EventArgs e)
      {
         _ = new ChangerPasswordUser().ShowDialog();
      }
   }
}
