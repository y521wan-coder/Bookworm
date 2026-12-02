namespace LanzouAccessibleClient.App.Services;

/// <summary>蓝奏云会话已失效（服务器返回 login not）时抛出，触发自动重新登录。</summary>
public sealed class SessionExpiredException : System.Exception
{
    public SessionExpiredException() : base("登录已过期，请重新登录。") { }
    public SessionExpiredException(string message) : base(message) { }
    public SessionExpiredException(string message, System.Exception inner) : base(message, inner) { }
}
