// @vitest-environment jsdom
import { cleanup, render, screen, fireEvent, waitFor } from '@testing-library/react';
import { afterEach, expect, test, vi } from 'vitest';
import { StaffingPanel, type Staffing } from './StaffingPanel';

afterEach(cleanup);

test('saves draft preference without making a dispatch or approval request',async () => {
  const save = vi.fn(async () => {});
  render(<StaffingPanel editable save={save} />);
  fireEvent.change(screen.getByLabelText(/下一份计划的团队偏好/), {target:{value:'solo'}});
  fireEvent.click(screen.getByRole('button',{name:'保存团队偏好'}));
  await waitFor(() => expect(save).toHaveBeenCalledWith('solo',undefined));
  expect(screen.getByText(/不授予权限/)).toBeTruthy();
});
test('shows actual participants, missing evidence and why the other choices were not selected',() => {
  const advice: Staffing = {mode:'solo',suggested:'solo',selection:'automatic',total:3,cases:0,first_pass:0,
    defects:0,rework:0,interrupted:0,interventions:0,unattended:0,uncertainty:'insufficient_evidence',
    model_version:'verified-v1',since:null,until:null,alternatives:{solo:'scope',specialists:'coordination',parallel:'no independent units'},
    required_specialties:[],roles:{workers:1,managers:0,reviewers:1,root:1,experts:0},
    measured:{orders:1,actual_participants:0,native_calls:0,measured_calls:0,input_tokens:0,timed_calls:0,summed_call_seconds:0}};
  render(<StaffingPanel advice={advice} editable={false} save={vi.fn()} />);
  expect(screen.getByText(/同类证据不足/)).toBeTruthy();
  expect(screen.getByText(/no independent units/)).toBeTruthy();
  expect(screen.getByText(/实际有已应用回执的参与者 0/)).toBeTruthy();
  expect(screen.queryByRole('button')).toBeNull();
});

test('does not silently discard a partially filled risk or specialties draft',async () => {
  const save = vi.fn(async () => {});
  render(<StaffingPanel editable save={save} />);
  fireEvent.change(screen.getByLabelText(/下一份计划的团队偏好/), {target:{value:'specialists'}});
  fireEvent.change(screen.getByLabelText('风险'), {target:{value:'high'}});
  fireEvent.change(screen.getByLabelText(/指定.*专业/), {target:{value:'QA'}});
  const button = screen.getByRole('button', {name:'保存团队偏好'}) as HTMLButtonElement;
  expect(button.disabled).toBe(true);
  expect(screen.getByRole('alert').textContent).toMatch(/模型版本/);
  fireEvent.change(screen.getByLabelText('任务类别'), {target:{value:'web'}});
  fireEvent.click(button);
  expect(save).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText('已登记的模型版本'), {target:{value:'v1'}});
  expect(button.disabled).toBe(false);
  fireEvent.click(button);
  await waitFor(() => expect(save).toHaveBeenCalledWith('specialists',expect.objectContaining({
    risk:'high', specialties:['QA'], task_family:'web', model_version:'v1'})));
});
