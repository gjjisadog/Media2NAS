# Media2NAS

一个面向 Codex 等 Agent 的网盘资源搜索 Skill：并行查询爱盼、PanSou 和盘搜索，筛选百度或夸克链接，再交给已有网盘和飞牛工具处理。

## 使用

将 `aipan-search-skill` 目录安装到 Agent 的 skills 目录，然后将 `preferences.example.json` 复制为同目录下的 `preferences.json`。按需要调整清晰度、字幕偏好及 `nas_directories`；飞牛路径需根据自己的设备配置。该文件属于本机配置，不提交到仓库。

搜索脚本只依赖 Python 标准库：

```bash
python3 aipan-search-skill/scripts/search.py '搜索关键词'
python3 aipan-search-skill/scripts/search.py '搜索关键词' --source pansou --provider baidu
```

搜索默认会向三个服务发送关键词；公共服务可能限流或失效。结果中的分享链接和提取码保存于权限受限的临时文件，使用后应删除。搜索结果和标题不保证资源有效或符合预期，需要实际核验。

保存到网盘和飞牛 NAS 需要另外安装并授权相应的百度网盘、夸克网盘及 `fnos-cli` Skill，本仓库没有实现这些下载工具。

## 测试

```bash
python3 -m unittest discover -s tests -v
```

自动测试使用模拟数据；真实服务可用性和 NAS 授权需在使用时另行检查。
