using Newtonsoft.Json;
using System;
using System.Collections.Generic;
using System.IO;
using System.Net;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Security.Cryptography;
using System.Text;
using System.Threading.Tasks;

namespace Delivery_Check
{
    public class ApiException : Exception
    {
        public HttpStatusCode StatusCode { get; }

        public ApiException(HttpStatusCode statusCode, string message) : base(message)
        {
            StatusCode = statusCode;
        }
    }

    public class UnauthorizedApiException : ApiException
    {
        public UnauthorizedApiException(string message) : base(HttpStatusCode.Unauthorized, message)
        {
        }
    }

    public class UserDto
    {
        [JsonProperty("id")] public int Id { get; set; }
        [JsonProperty("login")] public string Login { get; set; }
        [JsonProperty("is_admin")] public bool IsAdmin { get; set; }
        [JsonProperty("deleted")] public bool Deleted { get; set; }
    }

    public class LoginResponseDto
    {
        [JsonProperty("token")] public string Token { get; set; }
        [JsonProperty("expires_at")] public DateTime ExpiresAt { get; set; }
        [JsonProperty("user")] public UserDto User { get; set; }
    }

    public class OrganizationDto
    {
        [JsonProperty("id")] public int Id { get; set; }
        [JsonProperty("org_id")] public string OrgId { get; set; }
        [JsonProperty("org_name")] public string OrgName { get; set; }
        [JsonProperty("org_code")] public string OrgCode { get; set; }
    }

    public class OrderDto
    {
        [JsonProperty("id")] public int Id { get; set; }
        [JsonProperty("code")] public int Code { get; set; }
        [JsonProperty("order_time")] public string OrderTime { get; set; }
        [JsonProperty("step")] public string Step { get; set; }
        [JsonProperty("addr_phone")] public string AddrPhone { get; set; }
        [JsonProperty("can_delivered")] public string CanDelivered { get; set; }
        [JsonProperty("courier_received")] public string CourierReceived { get; set; }
        [JsonProperty("courier_gave")] public string CourierGave { get; set; }
        [JsonProperty("last")] public string Last { get; set; }
        [JsonProperty("description")] public string Description { get; set; }
        [JsonProperty("organization_id")] public string OrganizationId { get; set; }
        [JsonProperty("deleted")] public bool Deleted { get; set; }
        [JsonProperty("delivery")] public bool Delivery { get; set; }
        [JsonProperty("create_date")] public string CreateDate { get; set; }
        [JsonProperty("unique_code")] public string UniqueCode { get; set; }
    }

    public class OrderListResponseDto
    {
        [JsonProperty("items")] public List<OrderDto> Items { get; set; }
        [JsonProperty("total")] public int Total { get; set; }
    }

    public class OrderPatchDto
    {
        [JsonProperty("courier_received", NullValueHandling = NullValueHandling.Ignore)]
        public string CourierReceived { get; set; }

        [JsonProperty("courier_gave", NullValueHandling = NullValueHandling.Ignore)]
        public string CourierGave { get; set; }

        [JsonProperty("can_delivered", NullValueHandling = NullValueHandling.Ignore)]
        public string CanDelivered { get; set; }

        [JsonProperty("last", NullValueHandling = NullValueHandling.Ignore)]
        public string Last { get; set; }

        [JsonProperty("description", NullValueHandling = NullValueHandling.Ignore)]
        public string Description { get; set; }

        [JsonProperty("deleted", NullValueHandling = NullValueHandling.Ignore)]
        public bool? Deleted { get; set; }
    }

    public class AuditEntryDto
    {
        [JsonProperty("created_at")] public string CreatedAt { get; set; }
        [JsonProperty("user")] public string User { get; set; }
        [JsonProperty("caption_action")] public string CaptionAction { get; set; }
        [JsonProperty("action")] public string Action { get; set; }
        [JsonProperty("ip_address")] public string IpAddress { get; set; }
        [JsonProperty("source")] public string Source { get; set; }
    }

    public class AuditListResponseDto
    {
        [JsonProperty("items")] public List<AuditEntryDto> Items { get; set; }
    }

    internal class SavedSession
    {
        [JsonProperty("token")] public string Token { get; set; }
        [JsonProperty("login")] public string Login { get; set; }
    }

    internal class ErrorDetailDto
    {
        [JsonProperty("detail")] public object Detail { get; set; }
    }

    internal sealed class ApiClient
    {
        private const string DefaultBaseUrl = "https://delivery-api.chandraloca.ru";
        private static readonly Lazy<ApiClient> _instance = new Lazy<ApiClient>(() => new ApiClient());
        public static ApiClient Instance => _instance.Value;

        private readonly HttpClient _http;
        private readonly string _baseUrl;
        private readonly string _sessionPath;
        private string _token;

        public string CurrentLogin { get; private set; } = "";
        public bool CurrentIsAdmin { get; private set; } = false;
        public string SavedLogin { get; private set; } = "";
        public bool HasSavedToken => !string.IsNullOrEmpty(_token);

        private ApiClient()
        {
            ServicePointManager.SecurityProtocol |= SecurityProtocolType.Tls12;
            string envUrl = Environment.GetEnvironmentVariable("DELIVERY_API_URL");
            _baseUrl = string.IsNullOrWhiteSpace(envUrl) ? DefaultBaseUrl : envUrl.Trim().TrimEnd('/');

            _http = new HttpClient
            {
                Timeout = TimeSpan.FromSeconds(20)
            };
            _http.DefaultRequestHeaders.Accept.Add(new MediaTypeWithQualityHeaderValue("application/json"));

            string appData = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "DeliveryCheck");
            _sessionPath = Path.Combine(appData, "session.dat");
            LoadSession();
        }

        private void LoadSession()
        {
            try
            {
                if (!File.Exists(_sessionPath)) return;
                byte[] encrypted = File.ReadAllBytes(_sessionPath);
                byte[] plain = ProtectedData.Unprotect(encrypted, null, DataProtectionScope.CurrentUser);
                string json = Encoding.UTF8.GetString(plain);
                SavedSession session = JsonConvert.DeserializeObject<SavedSession>(json);
                if (session != null)
                {
                    _token = session.Token ?? "";
                    SavedLogin = session.Login ?? "";
                    CurrentLogin = SavedLogin;
                }
            }
            catch
            {
                _token = "";
            }
        }

        private void SaveSession(string token, string login)
        {
            try
            {
                string dir = Path.GetDirectoryName(_sessionPath);
                if (!string.IsNullOrEmpty(dir) && !Directory.Exists(dir))
                {
                    Directory.CreateDirectory(dir);
                }
                SavedSession session = new SavedSession { Token = token ?? "", Login = login ?? "" };
                byte[] plain = Encoding.UTF8.GetBytes(JsonConvert.SerializeObject(session));
                byte[] encrypted = ProtectedData.Protect(plain, null, DataProtectionScope.CurrentUser);
                File.WriteAllBytes(_sessionPath, encrypted);
            }
            catch
            {
                // Ignore disk persistence errors; token stays active in memory for this session.
            }
        }

        public void ClearSession(bool keepLogin = true)
        {
            _token = "";
            CurrentIsAdmin = false;
            if (!keepLogin)
            {
                SavedLogin = "";
                CurrentLogin = "";
            }
            SaveSession("", keepLogin ? SavedLogin : "");
        }

        private T Send<T>(HttpMethod method, string path, object body = null, bool requireAuth = true)
        {
            using (HttpRequestMessage req = new HttpRequestMessage(method, _baseUrl + path))
            {
                if (requireAuth && !string.IsNullOrEmpty(_token))
                {
                    req.Headers.Authorization = new AuthenticationHeaderValue("Bearer", _token);
                }
                if (body != null)
                {
                    string jsonBody = JsonConvert.SerializeObject(body);
                    req.Content = new StringContent(jsonBody, Encoding.UTF8, "application/json");
                }

                HttpResponseMessage resp;
                try
                {
                    resp = _http.SendAsync(req).GetAwaiter().GetResult();
                }
                catch (HttpRequestException ex)
                {
                    throw new ApiException(HttpStatusCode.ServiceUnavailable, "Нет связи с сервером: " + ex.Message);
                }
                catch (TaskCanceledException)
                {
                    throw new ApiException(HttpStatusCode.RequestTimeout, "Превышено время ожидания ответа сервера.");
                }

                using (resp)
                {
                    string responseText = resp.Content != null
                        ? resp.Content.ReadAsStringAsync().GetAwaiter().GetResult()
                        : "";

                    if (!resp.IsSuccessStatusCode)
                    {
                        string detail = ExtractErrorDetail(responseText, resp.StatusCode);
                        if (resp.StatusCode == HttpStatusCode.Unauthorized)
                        {
                            if (requireAuth)
                            {
                                ClearSession(keepLogin: true);
                            }
                            throw new UnauthorizedApiException(detail);
                        }
                        throw new ApiException(resp.StatusCode, detail);
                    }

                    if (typeof(T) == typeof(object) || string.IsNullOrWhiteSpace(responseText))
                    {
                        return default(T);
                    }

                    return JsonConvert.DeserializeObject<T>(responseText);
                }
            }
        }

        private static string ExtractErrorDetail(string body, HttpStatusCode status)
        {
            if (!string.IsNullOrWhiteSpace(body))
            {
                try
                {
                    ErrorDetailDto dto = JsonConvert.DeserializeObject<ErrorDetailDto>(body);
                    if (dto != null && dto.Detail != null)
                    {
                        return dto.Detail.ToString();
                    }
                }
                catch
                {
                    // Fall back to status code text
                }
            }
            return $"Ошибка сервера ({(int)status})";
        }

        public UserDto Login(string login, string password)
        {
            LoginResponseDto resp = Send<LoginResponseDto>(
                HttpMethod.Post,
                "/api/v1/auth/login",
                new { login = login, password = password },
                requireAuth: false);

            _token = resp.Token;
            CurrentLogin = resp.User.Login;
            SavedLogin = resp.User.Login;
            CurrentIsAdmin = resp.User.IsAdmin;
            SaveSession(_token, CurrentLogin);
            return resp.User;
        }

        public UserDto GetMe()
        {
            UserDto user = Send<UserDto>(HttpMethod.Get, "/api/v1/auth/me");
            CurrentLogin = user.Login;
            SavedLogin = user.Login;
            CurrentIsAdmin = user.IsAdmin;
            return user;
        }

        public void Logout()
        {
            try
            {
                if (!string.IsNullOrEmpty(_token))
                {
                    Send<object>(HttpMethod.Post, "/api/v1/auth/logout");
                }
            }
            catch
            {
                // Always clear local session even if server logout fails
            }
            finally
            {
                ClearSession(keepLogin: true);
            }
        }

        public void ChangeOwnPassword(string oldPassword, string newPassword)
        {
            Send<object>(
                HttpMethod.Post,
                "/api/v1/auth/change-password",
                new { old_password = oldPassword, new_password = newPassword });
            ClearSession(keepLogin: true);
        }

        public List<OrganizationDto> GetOrganizations()
        {
            return Send<List<OrganizationDto>>(HttpMethod.Get, "/api/v1/organizations")
                ?? new List<OrganizationDto>();
        }

        public List<OrderDto> GetOrders(DateTime date)
        {
            string qDate = date.ToString("yyyy-MM-dd");
            OrderListResponseDto resp = Send<OrderListResponseDto>(
                HttpMethod.Get,
                $"/api/v1/orders?date={qDate}&limit=2000");
            return resp?.Items ?? new List<OrderDto>();
        }

        public OrderDto CreateOrder(DateTime createDate, string description)
        {
            return Send<OrderDto>(
                HttpMethod.Post,
                "/api/v1/orders",
                new
                {
                    create_date = createDate.ToString("yyyy-MM-dd"),
                    description = description,
                    code = 0,
                    order_time = "00:00",
                    step = "00:00",
                    addr_phone = "+7",
                    can_delivered = "00:00",
                    organization_id = "",
                    delivery = true
                });
        }

        public OrderDto PatchOrder(int orderId, OrderPatchDto patch)
        {
            return Send<OrderDto>(new HttpMethod("PATCH"), $"/api/v1/orders/{orderId}", patch);
        }

        public void DeleteOrder(int orderId)
        {
            Send<object>(HttpMethod.Delete, $"/api/v1/orders/{orderId}");
        }

        public List<UserDto> GetUsers()
        {
            return Send<List<UserDto>>(HttpMethod.Get, "/api/v1/users") ?? new List<UserDto>();
        }

        public UserDto CreateUser(string login, string password, bool isAdmin = false)
        {
            return Send<UserDto>(
                HttpMethod.Post,
                "/api/v1/users",
                new { login = login, password = password, is_admin = isAdmin });
        }

        public UserDto UpdateUserPassword(int userId, string newPassword)
        {
            return Send<UserDto>(
                new HttpMethod("PATCH"),
                $"/api/v1/users/{userId}",
                new { password = newPassword });
        }

        public void DeleteUser(int userId)
        {
            Send<object>(HttpMethod.Delete, $"/api/v1/users/{userId}");
        }

        public List<AuditEntryDto> GetAudit(string userLogin, int limit = 300)
        {
            string encodedUser = Uri.EscapeDataString(userLogin ?? "");
            AuditListResponseDto resp = Send<AuditListResponseDto>(
                HttpMethod.Get,
                $"/api/v1/audit?user={encodedUser}&limit={limit}");
            return resp?.Items ?? new List<AuditEntryDto>();
        }
    }
}
