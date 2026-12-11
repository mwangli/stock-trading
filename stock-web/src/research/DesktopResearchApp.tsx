// AI_GENERATE_START-

import { useMemo, useState } from 'react';
import { Button, Card, Form, Input, Space, Typography } from 'antd';
import CommandWorkspace from '../commands/CommandWorkspace';
import { localCommandTransport, type LocalCoreSettings } from '../commands/transport';
import '../desktop/styles/app.css';
import '../commands/styles.css';

const SETTINGS_KEY = 'stock-research-core-settings';

const readSettings = (): LocalCoreSettings => {
  try {
    const value = JSON.parse(window.localStorage.getItem(SETTINGS_KEY) ?? 'null') as Partial<LocalCoreSettings> | null;
    return { pythonExecutable: value?.pythonExecutable || '', projectDir: value?.projectDir || '' };
  } catch {
    return { pythonExecutable: '', projectDir: '' };
  }
};

export default function DesktopResearchApp() {
  const [settings, setSettings] = useState<LocalCoreSettings>(readSettings);
  const [connected, setConnected] = useState(false);
  const transport = useMemo(() => localCommandTransport(settings), [settings]);

  const connect = (value: LocalCoreSettings) => {
    const next = { pythonExecutable: value.pythonExecutable.trim(), projectDir: value.projectDir.trim() };
    window.localStorage.setItem(SETTINGS_KEY, JSON.stringify(next));
    setSettings(next);
    setConnected(true);
  };

  return (
    <main className="research-shell">
      <Typography.Title level={2}>本地模型研究</Typography.Title>
      <Typography.Paragraph type="secondary">使用与线上相同的 Python 核心进行探索、训练和回测；数据与研究状态留在本机，选定模型通过交付包发布。</Typography.Paragraph>
      <Card title="本地 Python 环境" className="research-settings">
        <Form<LocalCoreSettings> layout="vertical" initialValues={settings} onFinish={connect}>
          <Form.Item name="pythonExecutable" label="Python 可执行文件（绝对路径）" rules={[{ required: true, whitespace: true, message: '请输入本地虚拟环境 python.exe 的绝对路径' }]}>
            <Input placeholder="C:\\...\\.venv\\Scripts\\python.exe" />
          </Form.Item>
          <Form.Item name="projectDir" label="项目根目录（绝对路径）" rules={[{ required: true, whitespace: true, message: '请输入保存本地 data 的项目根目录绝对路径' }]}>
            <Input placeholder="包含 stock-core 与 data 的项目目录" />
          </Form.Item>
          <Space wrap>
            <Button type="primary" htmlType="submit">{connected ? '更新环境并重新连接' : '连接本地核心'}</Button>
            <Typography.Text type="secondary">不会安装依赖，也不会启动本地 Java 或 HTTP 服务。</Typography.Text>
          </Space>
        </Form>
      </Card>
      {connected && <CommandWorkspace key={`${settings.pythonExecutable}:${settings.projectDir}`} transport={transport} local />}
    </main>
  );
}

// AI_GENERATE_END-
