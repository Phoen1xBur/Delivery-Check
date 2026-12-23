using System;
using System.Globalization;
using System.Windows.Forms;

namespace Delivery_Check
{
   class Order
   {
      private readonly int id;
      private readonly int code;
      private readonly DateTime orderTime;
      private readonly string step;
      private readonly string addrPhone;

      public int Id => id;
      public DateTime CanDelivered { get; set; }
      public DateTime CourierGave { get; set; }
      public string CourierReceived { get; set; }
      public string Last { get; set; }
      public string Description { get; set; }
      public string OrgId { get; }
      public byte isDelivery { get; }
      public byte CountPrinted = 0;

      public Order()
      {
         id = 0;
         code = 0;
         orderTime = DateTime.MinValue;
         CanDelivered = DateTime.MinValue;
         CourierReceived = "";
         CourierGave = DateTime.MinValue;
         step = "";
         addrPhone = "";
         Last = "-";
         Description = "";
         isDelivery = GridFilterName.delivery;
         OrgId = "";
      }

      public Order(
         int id, int code, DateTime orderTime, string step, string addrPhone,
         DateTime canDelivered, string courierReceived, DateTime courierGave,
         string last, string description, string orgId, byte isDelivery)
      {
         this.id = id;
         this.code = code;
         this.orderTime = orderTime;
         this.CanDelivered = canDelivered;
         this.CourierReceived = courierReceived ?? "";
         this.CourierGave = courierGave;
         this.step = step ?? "00:00";
         this.addrPhone = addrPhone ?? "";
         this.Last = last ?? "";
         this.Description = description ?? "";
         this.isDelivery = isDelivery;
         this.OrgId = orgId ?? "";
      }

      public static Order FromDto(OrderDto dto)
      {
         DateTime orderTime = ParseTimeOrMin(dto.OrderTime);
         string step = (string.IsNullOrEmpty(dto.Step) || dto.Step == "ERROR") ? "00:00" : dto.Step;
         DateTime canDelivered = (string.IsNullOrEmpty(dto.CanDelivered) || dto.CanDelivered == "ERROR")
            ? DateTime.MinValue
            : ParseTimeOrMin(dto.CanDelivered);
         DateTime courierGave = string.IsNullOrEmpty(dto.CourierGave)
            ? DateTime.MinValue
            : ParseTimeOrMin(dto.CourierGave);
         byte deliveryFlag = dto.Delivery ? GridFilterName.delivery : GridFilterName.noDelivery;

         return new Order(
            dto.Id,
            dto.Code,
            orderTime,
            step,
            dto.AddrPhone ?? "",
            canDelivered,
            dto.CourierReceived ?? "",
            courierGave,
            dto.Last ?? "",
            dto.Description ?? "",
            dto.OrganizationId ?? "",
            deliveryFlag);
      }

      private static DateTime ParseTimeOrMin(string value)
      {
         if (string.IsNullOrWhiteSpace(value)) return DateTime.MinValue;
         if (DateTime.TryParseExact(value.Trim(), "HH:mm", CultureInfo.InvariantCulture, DateTimeStyles.None, out DateTime parsed))
            return parsed;
         if (DateTime.TryParse(value, out parsed))
            return parsed;
         return DateTime.MinValue;
      }

      public void PutInTable(DataGridViewRow grid)
      {
         grid.Cells[GridColumnName.code].Value = code;
         grid.Cells[GridColumnName.orderTime].Value = orderTime.ToString("HH:mm");
         grid.Cells[GridColumnName.step].Value = step;
         grid.Cells[GridColumnName.addrPhone].Value = addrPhone;
         grid.Cells[GridColumnName.courerReceived].Value = CourierReceived;
         grid.Cells[GridColumnName.courerGave].Value = IsTimeZero(CourierGave) ? "" : CourierGave.ToString("HH:mm");
         grid.Cells[GridColumnName.canDelivered].Value = CanDelivered.ToString("HH:mm");
         grid.Cells[GridColumnName.last].Value = Last;
         grid.Cells[GridColumnName.description].Value = Description;
      }

      public bool IsItCode(int code)
      {
         return this.code == code;
      }

      public int GetCode()
      {
         return code;
      }

      public string GetPhone()
      {
         return addrPhone;
      }

      public void ApiUpdateCourierGave(DateTime courierGaveTime, string lastStr)
      {
         CourierGave = courierGaveTime;
         Last = lastStr ?? "";
         string gaveVal = IsTimeZero(courierGaveTime) ? "" : courierGaveTime.ToString("HH:mm");
         ApiClient.Instance.PatchOrder(id, new OrderPatchDto
         {
            CourierGave = gaveVal,
            Last = Last
         });
      }

      public void ApiUpdateCourierReceived(string courierReceivedTime)
      {
         CourierReceived = courierReceivedTime ?? "";
         ApiClient.Instance.PatchOrder(id, new OrderPatchDto
         {
            CourierReceived = CourierReceived
         });
      }

      public void ApiUpdateCanDelivery(DateTime canDeliveredTime, string lastStr)
      {
         CanDelivered = canDeliveredTime;
         OrderPatchDto patch = new OrderPatchDto
         {
            CanDelivered = CanDelivered.ToString("HH:mm")
         };
         if (lastStr != null)
         {
            Last = lastStr;
            patch.Last = Last;
         }
         ApiClient.Instance.PatchOrder(id, patch);
      }

      public void ApiUpdateDescription(string desc)
      {
         Description = desc ?? "";
         ApiClient.Instance.PatchOrder(id, new OrderPatchDto
         {
            Description = Description
         });
      }

      public void ApiDelete()
      {
         ApiClient.Instance.DeleteOrder(id);
      }

      private bool IsTimeZero(DateTime time)
      {
         return time == DateTime.MinValue || time.ToString("HHmm") == "0000";
      }
   }
}

public static class GridColumnName
{
   public static byte code = 0;
   public static byte orderTime = 1;
   public static byte step = 2;
   public static byte addrPhone = 3;
   public static byte courerReceived = 4;
   public static byte courerGave = 5;
   public static byte canDelivered = 6;
   public static byte last = 7;
   public static byte description = 8;
   public static byte orgId = 9;
}

public static class GridFilterName
{
   public static byte delivery = 0;
   public static byte noDelivery = 1;
   public static byte all = 2;
}
