# 消息源分批修复执行记录

2026-12-03，北京时间。进行中，尚未全部完成。

## 第一批 P0：SNOW、FT列表与Newswire全族

- 代码706475cfe已推送codex/source-recurrence-repair-20261203；68项定向回归通过。
- 生产UTC13:27:51–13:28:25依次窄发布Collector、Bus、BODY，使用各自原镜像叠加七个以内模块，不更换Site Access、Supervisor或Worker。三个容器均running、restart0。
- SNOW source version20→21，只增加既有body_http_route=us-standard-5；原2秒周期、32槽、其他端点和绑定保留。真实新财报使用官方IR HTML，生产IrBodyReader canary为200/FULL/51926字符，末段含现金流脚注及IR联系人；未强制发布旧文章。
- UTC13:29:18当前状态：IR24入口、FT19绑定、PRN19、BW19、Globe38、ACCESS19、Newsfile19全部正常。仍需累计正式窗口，不将首个绿色截面当长期验收。
- 投入本批前Collector因另一项存储重建持有排他锁而重启；没有删除锁或终止该任务。重建完成后原Collector先恢复健康，本批才发布。该中断与本批补丁区分记录。

## 待完成

P0持续观察和历史读取角色同步；P2、FT BODY；Investing有限实验与条件实现；行业HTTP长尾；其余P3。取舍及最终未完成边界随实际证据补充。
